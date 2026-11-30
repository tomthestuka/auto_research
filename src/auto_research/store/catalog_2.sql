-- The store catalog, version 2 (on top of catalog.sql, version 1): a product the human retires.
--
-- Applied by `auto_research.store.catalog.apply_schema` in the same transaction as catalog.sql on a
-- fresh install, and alone on a version-1 catalog (the upgrade). Every statement here leaves a
-- version-1 catalog and a fresh one the same.
--
-- A retired product (state 'retired') is one the human took out of the store to free its space
-- (`python -m auto_research.store retire`, as the human's own login, ar_human): catalog.retire records
-- it (and moves its "current" pointer off it), the runtime deletes its object versions with the admin
-- key, and catalog.retire_done records that. Its rows stay (append-only): the event log names every
-- object it held. No agent role retires, deletes, or makes a retired recipe again.

SET ROLE owner;

ALTER TABLE catalog.product DROP CONSTRAINT product_state_check,
  ADD CONSTRAINT product_state_check
  CHECK (state IN ('claimed', 'committed', 'verified', 'failed', 'nondeterministic', 'retired'));

-- Claim a recipe before running it. Returns {status, recipe_hash, ...}:
--   claimed           the caller holds it until lease_until (new, renewed, taken over from an
--                     expired claim, or retried after a failure); generation names the production
--                     (1 first, +1 per takeover, retry, or restart by its owner after expiry; renewing a
--                     live lease keeps it and the claim time), and the helper writes its folder from it
--   in_progress       another agent holds a live claim: owner, lease_until, generation
--   reuse             already committed: objects lists the stored versions to read
--   failed            its stored objects failed verification; reason says why (a human decides)
--   nondeterministic  one recipe gave two different outputs; reason says what was seen
--   retired           the human retired it and its bytes are deleted (catalog.retire); reason says why.
--                     It is never made again: a human who wants it back stores it under another recipe
-- A lease runs on the wall clock (clock_timestamp), so a claim made late in a long transaction
-- still gets its whole lease. Call it outside an open transaction (autocommit): a claim inside one
-- holds the row until that transaction ends, and other agents wait on it.
CREATE OR REPLACE FUNCTION catalog.claim(recipe jsonb, lease interval DEFAULT interval '1 hour') RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
DECLARE
  problem text := catalog._recipe_problem(recipe);
  me text := session_user;
  h text;
  p catalog.product;
  action text;
  lease_end timestamptz := clock_timestamp() + lease;
BEGIN
  IF problem IS NOT NULL THEN
    RAISE EXCEPTION 'claim refused: %', problem USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF lease IS NULL OR lease <= interval '0' OR lease > interval '1 day' THEN
    RAISE EXCEPTION 'claim refused: a lease lies between 0 and 1 day (renew it by claiming again)'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  h := catalog.recipe_hash(recipe);
  INSERT INTO catalog.product (recipe_hash, kind, subject, recipe, state, owner, lease_until, claimed_at)
  VALUES (h, recipe ->> 'kind', recipe ->> 'subject', recipe, 'claimed', me, lease_end, clock_timestamp())
  ON CONFLICT (recipe_hash) DO NOTHING;
  IF FOUND THEN
    PERFORM catalog._log('claim', h, jsonb_build_object('lease_until', lease_end));
    RETURN jsonb_build_object('status', 'claimed', 'recipe_hash', h, 'owner', me, 'lease_until', lease_end,
                              'generation', 1);
  END IF;

  SELECT * INTO p FROM catalog.product WHERE product.recipe_hash = h FOR UPDATE;
  IF p.state IN ('committed', 'verified') THEN
    PERFORM catalog._log('claim.reuse', h, jsonb_build_object('state', p.state));
    RETURN jsonb_build_object('status', 'reuse', 'recipe_hash', h, 'state', p.state, 'owner', p.owner,
                              'generation', p.generation, 'objects', catalog._objects(h));
  ELSIF p.state IN ('nondeterministic', 'retired')
        OR (p.state = 'failed' AND EXISTS (SELECT FROM catalog.object o WHERE o.recipe_hash = h)) THEN
    -- its objects hold the recipe's keys (written once), so no retry can store a product there; a
    -- retired product stays retired (its object rows name deleted versions)
    PERFORM catalog._log('claim.' || p.state, h, '{}');
    RETURN jsonb_build_object('status', p.state, 'recipe_hash', h, 'reason', p.reason);
  ELSIF p.state = 'claimed' AND p.owner <> me AND p.lease_until > clock_timestamp() THEN
    PERFORM catalog._log('claim.in_progress', h, jsonb_build_object('owner', p.owner));
    RETURN jsonb_build_object('status', 'in_progress', 'recipe_hash', h, 'owner', p.owner,
                              'lease_until', p.lease_until, 'generation', p.generation);
  END IF;

  -- a renewal of a live lease continues the production; anything else starts a new one (a new
  -- generation and claim time): a retry after a fail, a takeover, or its owner restarting after expiry
  action := CASE WHEN p.state = 'failed' THEN 'claim.retry'
                 WHEN p.owner = me AND p.lease_until > clock_timestamp() THEN 'claim.renew'
                 WHEN p.owner = me THEN 'claim.restart'
                 ELSE 'claim.takeover' END;
  UPDATE catalog.product
     SET state = 'claimed', owner = me, lease_until = lease_end, reason = NULL,
         claimed_at = CASE WHEN action = 'claim.renew' THEN p.claimed_at ELSE clock_timestamp() END,
         generation = CASE WHEN action = 'claim.renew' THEN p.generation ELSE p.generation + 1 END
   WHERE product.recipe_hash = h;
  PERFORM catalog._log(action, h, jsonb_build_object('previous_owner', p.owner, 'previous_state', p.state,
                                                     'lease_until', lease_end,
                                                     'generation', (SELECT q.generation FROM catalog.product q
                                                                    WHERE q.recipe_hash = h)));
  RETURN jsonb_build_object('status', 'claimed', 'recipe_hash', h, 'owner', me, 'lease_until', lease_end,
                            'generation', (SELECT q.generation FROM catalog.product q WHERE q.recipe_hash = h));
END $$;

-- The human retires a product (its own login only, as clear_flag): state 'retired', its reason kept,
-- one `retire` event naming every object it recorded and the state it left. A product being made
-- (a live claim) is refused, as are an unknown or already retired one and a blank reason; an expired
-- claim (a production abandoned, its partial bytes unadopted) may be retired: its owner's late commit
-- or fail, and the reconciler's adopt_orphan, all need the claimed state, so none lands after it. When the
-- product is current for its (bucket, kind, subject), the pointer moves in the same transaction to
-- `replacement` (the newest qualifying other product, chosen by the reconciler's rule; NULL for
-- none), compared-and-swapped on `expected_seq`: on a mismatch nothing changes and
-- {status: mismatch, current} comes back. `replacement` is refused unless it is a verified product of
-- that (bucket, kind, subject) carrying no live flag. The move is a history row and a
-- `move_current` event, never a human override (it holds nothing against a later promotion).
-- Returns {status: retired, recipe_hash, previous_state, objects, pointer: {...} | null}.
CREATE FUNCTION catalog.retire(hash text, reason text, replacement text, expected_seq bigint) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
DECLARE
  p catalog.product;
  q catalog.product;
  c catalog.current;
  why text;
  moved jsonb := NULL;
BEGIN
  IF NOT catalog._as_human() THEN
    RAISE EXCEPTION 'retire refused: % is not the human''s own login; retire as it', catalog._authenticated()
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF btrim(coalesce(retire.reason, '')) = '' THEN
    RAISE EXCEPTION 'retire refused: give the reason' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  SELECT * INTO p FROM catalog.product pr WHERE pr.recipe_hash = retire.hash FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'retire refused: no product %', retire.hash USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF p.state = 'retired' THEN
    RAISE EXCEPTION 'retire refused: product % is already retired', retire.hash
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF p.state = 'claimed' AND p.lease_until > clock_timestamp() THEN
    RAISE EXCEPTION 'retire refused: product % is being made (claimed by % until %); retire it once it is committed, failed or its claim has expired',
      retire.hash, p.owner, p.lease_until USING ERRCODE = 'invalid_parameter_value';
  END IF;
  SELECT * INTO c FROM catalog.current cur WHERE cur.recipe_hash = retire.hash FOR UPDATE;
  IF FOUND THEN
    IF expected_seq IS DISTINCT FROM c.seq THEN
      RETURN jsonb_build_object('status', 'mismatch', 'current', to_jsonb(c));
    END IF;
    IF replacement IS NOT NULL THEN
      SELECT * INTO q FROM catalog.product pr WHERE pr.recipe_hash = replacement FOR SHARE;
      IF NOT FOUND OR q.state <> 'verified' OR q.recipe_hash = retire.hash OR q.bucket IS DISTINCT FROM c.bucket
         OR q.kind <> c.kind OR q.subject <> c.subject
         OR EXISTS (SELECT FROM catalog.live_flag f WHERE f.recipe_hash = replacement) THEN
        RAISE EXCEPTION 'retire refused: % is not a verified, unflagged other product of (%, %, %)',
          replacement, c.bucket, c.kind, c.subject USING ERRCODE = 'invalid_parameter_value';
      END IF;
    END IF;
    why := format('product %s retired by the human: %s', retire.hash, retire.reason);
    UPDATE catalog.current cur
       SET recipe_hash = replacement, seq = c.seq + 1, moved_by = catalog._authenticated(), moved_at = now(),
           reason = why, human_override = false
     WHERE cur.bucket = c.bucket AND cur.kind = c.kind AND cur.subject = c.subject;
    INSERT INTO catalog.current_history (bucket, kind, subject, seq, recipe_hash, previous, moved_by, moved_at, reason)
    VALUES (c.bucket, c.kind, c.subject, c.seq + 1, replacement, retire.hash, catalog._authenticated(), now(), why);
    PERFORM catalog._log('move_current', replacement, jsonb_build_object('bucket', c.bucket, 'kind', c.kind,
                         'subject', c.subject, 'seq', c.seq + 1, 'previous', retire.hash, 'reason', why));
    moved := jsonb_build_object('bucket', c.bucket, 'kind', c.kind, 'subject', c.subject, 'seq', c.seq + 1,
                                'recipe_hash', replacement);
  END IF;
  UPDATE catalog.product pr SET state = 'retired', reason = retire.reason, lease_until = NULL
   WHERE pr.recipe_hash = retire.hash;
  PERFORM catalog._log('retire', retire.hash, jsonb_build_object('reason', retire.reason,
                       'previous_state', p.state, 'objects', catalog._objects(retire.hash), 'pointer', moved));
  RETURN jsonb_build_object('status', 'retired', 'recipe_hash', retire.hash, 'previous_state', p.state,
                            'objects', catalog._objects(retire.hash), 'pointer', moved);
END $$;

-- The human records that a retired product's bytes are deleted (its own login only): one
-- `retire.deleted` event naming the versions deleted and those already gone. Refuses a product that
-- is not retired, or whose deletion is already recorded.
CREATE FUNCTION catalog.retire_done(hash text, deleted jsonb, absent jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
BEGIN
  IF NOT catalog._as_human() THEN
    RAISE EXCEPTION 'retire_done refused: % is not the human''s own login', catalog._authenticated()
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  PERFORM FROM catalog.product pr WHERE pr.recipe_hash = retire_done.hash AND pr.state = 'retired' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'retire_done refused: product % is not retired', retire_done.hash
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF EXISTS (SELECT FROM catalog.event e WHERE e.action = 'retire.deleted' AND e.recipe_hash = retire_done.hash) THEN
    RAISE EXCEPTION 'retire_done refused: the deletion of product % is already recorded', retire_done.hash
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF jsonb_typeof(deleted) IS DISTINCT FROM 'array' OR jsonb_typeof(absent) IS DISTINCT FROM 'array' THEN
    RAISE EXCEPTION 'retire_done refused: deleted and absent are lists of versions'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  PERFORM catalog._log('retire.deleted', retire_done.hash, jsonb_build_object('deleted', deleted, 'absent', absent));
  RETURN jsonb_build_object('status', 'deleted', 'recipe_hash', retire_done.hash, 'deleted', deleted, 'absent', absent);
END $$;

REVOKE ALL ON FUNCTION catalog.claim(jsonb, interval) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog.retire(text, text, text, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog.retire_done(text, jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION catalog.claim(jsonb, interval) TO producer;

RESET ROLE;
