-- The store catalog, version 3 (on top of catalog_2.sql): a unit retires a product, and every retire
-- moves its product's object rows into `catalog.retired_object`.
--
-- Applied by `auto_research.store.catalog.apply_schema` after catalog.sql and catalog_2.sql on a fresh
-- install, and alone on a version-2 catalog (the upgrade). Every statement here leaves a version-2
-- catalog and a fresh one the same.
--
-- A retire (the human's, or the runtime's reconciler login acting for a unit, `unit` = {run, instance})
-- moves the product's `catalog.object` rows into `catalog.retired_object` under its `retire` event, so a
-- reader of `catalog.object` (the toolkit's catalog, `_objects`, the reconciler) sees only versions the
-- store holds. A recipe a unit retired is made again by `catalog.claim` (a new generation); the human's
-- retire stays final.

SET ROLE owner;

-- One object version a retire took out of `catalog.object` (its row as recorded, and the `retire` event
-- that moved it). Append-only, like `object`.
CREATE TABLE catalog.retired_object (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  store text NOT NULL,
  bucket text NOT NULL,
  key text NOT NULL,
  version_id text NOT NULL,
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  size bigint NOT NULL CHECK (size >= 0),
  recipe_hash text NOT NULL REFERENCES catalog.product,
  created_by text NOT NULL,
  created_at timestamptz NOT NULL,
  retire_event bigint NOT NULL,  -- the catalog.event id (no foreign key: event refuses TRUNCATE by its trigger)
  UNIQUE (store, bucket, key, version_id)
);
CREATE INDEX retired_object_recipe ON catalog.retired_object (recipe_hash);
CREATE TRIGGER retired_object_append_only BEFORE UPDATE OR DELETE ON catalog.retired_object
  FOR EACH ROW EXECUTE FUNCTION catalog.refuse_change();
CREATE TRIGGER retired_object_no_truncate BEFORE TRUNCATE ON catalog.retired_object
  FOR EACH STATEMENT EXECUTE FUNCTION catalog.refuse_change();
GRANT SELECT ON catalog.retired_object TO reader;

-- `catalog.object` stays append-only, except that a retire moves a product's rows out: a DELETE runs only
-- inside `catalog.retire`, which names the product it retires in the transaction-local setting
-- `catalog.retiring`, and passes only for a row of that product, retired, that `retired_object` already holds.
CREATE FUNCTION catalog.object_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  retiring text := nullif(current_setting('catalog.retiring', true), '');
BEGIN
  IF TG_OP = 'DELETE' AND retiring IS NOT NULL
     AND (TG_LEVEL = 'STATEMENT'
          OR (OLD.recipe_hash = retiring
              AND EXISTS (SELECT FROM catalog.product p WHERE p.recipe_hash = OLD.recipe_hash AND p.state = 'retired')
              AND EXISTS (SELECT FROM catalog.retired_object r WHERE r.store = OLD.store AND r.bucket = OLD.bucket
                          AND r.key = OLD.key AND r.version_id = OLD.version_id AND r.recipe_hash = OLD.recipe_hash))) THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'catalog.% is append-only: % refused', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;
DROP TRIGGER object_immutable ON catalog.object;
CREATE TRIGGER object_immutable BEFORE UPDATE OR DELETE ON catalog.object
  FOR EACH ROW EXECUTE FUNCTION catalog.object_change();
CREATE TRIGGER object_delete BEFORE DELETE ON catalog.object
  FOR EACH STATEMENT EXECUTE FUNCTION catalog.object_change();

-- Moves product `hash`'s object rows into `retired_object` under retire event `ev` (a retire's last step).
CREATE FUNCTION catalog._move_retired(hash text, ev bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO catalog.retired_object (store, bucket, key, version_id, sha256, size, recipe_hash, created_by,
                                      created_at, retire_event)
  SELECT o.store, o.bucket, o.key, o.version_id, o.sha256, o.size, o.recipe_hash, o.created_by, o.created_at, ev
    FROM catalog.object o WHERE o.recipe_hash = hash ORDER BY o.id;
  PERFORM set_config('catalog.retiring', hash, true);
  DELETE FROM catalog.object o WHERE o.recipe_hash = hash;
  PERFORM set_config('catalog.retiring', '', true);
END $$;

-- Whether this session is the runtime's own reconciler login: authenticated as a non-superuser login,
-- not impersonated, and a member of reconciler.
CREATE FUNCTION catalog._as_reconciler() RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT catalog._authenticated() = session_user::text
     AND NOT coalesce((SELECT r.rolsuper FROM pg_roles r WHERE r.rolname = catalog._authenticated()), true)
     AND EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                 JOIN pg_roles g ON g.oid = m.roleid WHERE r.rolname = session_user AND g.rolname = 'reconciler')
$$;

-- Who may retire, or record a retire done: with no `unit`, the human's own login; with one, the
-- runtime's reconciler login, `unit` exactly {run, instance}, non-empty strings. Raises otherwise.
CREATE FUNCTION catalog._retire_caller(act text, unit jsonb) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF unit IS NULL THEN
    IF NOT catalog._as_human() THEN
      RAISE EXCEPTION '% refused: % is not the human''s own login; retire as it', act, catalog._authenticated()
        USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN;
  END IF;
  IF NOT catalog._as_reconciler() THEN
    RAISE EXCEPTION '% refused: % is not the runtime''s reconciler login; a unit retires through it', act,
      catalog._authenticated() USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF jsonb_typeof(unit) <> 'object'
     OR (SELECT array_agg(x ORDER BY x COLLATE "C") FROM jsonb_object_keys(unit) x)
        IS DISTINCT FROM ARRAY['instance', 'run']
     OR EXISTS (SELECT FROM jsonb_each(unit) e WHERE jsonb_typeof(e.value) <> 'string' OR btrim(e.value #>> '{}') = '') THEN
    RAISE EXCEPTION '% refused: unit is {run, instance}, non-empty strings', act
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
END $$;

-- The latest `retire` event of a product: its id and the unit it was for (its `by`; NULL for the human's).
CREATE FUNCTION catalog._latest_retire(hash text, OUT id bigint, OUT unit jsonb) LANGUAGE sql STABLE AS $$
  SELECT e.id, nullif(e.detail -> 'by', 'null'::jsonb) FROM catalog.event e
   WHERE e.action = 'retire' AND e.recipe_hash = hash ORDER BY e.id DESC LIMIT 1
$$;

-- Whether the deletion of a product's latest retire is recorded (a `retire.deleted` event after it).
CREATE FUNCTION catalog._retire_deleted(hash text) RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT FROM catalog.event e WHERE e.action = 'retire.deleted' AND e.recipe_hash = hash
                    AND e.id > coalesce((catalog._latest_retire(hash)).id, 0))
$$;

-- Claim a recipe before running it (catalog_2.sql's, with one change): a product a unit retired
-- (its latest `retire` event names a unit) is made again once that retire's deletion is recorded:
-- claimed by the caller, generation + 1, event `claim.reproduce`; until then it answers `retired`, its
-- reason saying the deletion is under way (a deletion lists the store for versions naming the recipe, so
-- a production started before it ends would lose its uploads; review F1). A product the human retired
-- still answers `retired`: it is never made again.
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
  ELSIF p.state = 'nondeterministic'
        OR (p.state = 'retired' AND (catalog._latest_retire(h)).unit IS NULL)
        OR (p.state = 'failed' AND EXISTS (SELECT FROM catalog.object o WHERE o.recipe_hash = h)) THEN
    -- its objects hold the recipe's keys (written once), so no retry can store a product there; a
    -- product the human retired stays retired
    PERFORM catalog._log('claim.' || p.state, h, '{}');
    RETURN jsonb_build_object('status', p.state, 'recipe_hash', h, 'reason', p.reason);
  ELSIF p.state = 'retired' AND NOT catalog._retire_deleted(h) THEN
    PERFORM catalog._log('claim.retired', h, jsonb_build_object('deletion', 'under way'));
    RETURN jsonb_build_object('status', 'retired', 'recipe_hash', h, 'reason',
      format('%s; the deletion of its bytes is under way, and it is made again once that deletion is recorded '
             '(the next launch completes a deletion cut short)', p.reason));
  ELSIF p.state = 'claimed' AND p.owner <> me AND p.lease_until > clock_timestamp() THEN
    PERFORM catalog._log('claim.in_progress', h, jsonb_build_object('owner', p.owner));
    RETURN jsonb_build_object('status', 'in_progress', 'recipe_hash', h, 'owner', p.owner,
                              'lease_until', p.lease_until, 'generation', p.generation);
  END IF;

  -- a renewal of a live lease continues the production; anything else starts a new one (a new
  -- generation and claim time): a product a unit retired made again, a retry after a fail, a takeover,
  -- or its owner restarting after expiry
  action := CASE WHEN p.state = 'retired' THEN 'claim.reproduce'
                 WHEN p.state = 'failed' THEN 'claim.retry'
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

DROP FUNCTION catalog.retire(text, text, text, bigint);
DROP FUNCTION catalog.retire_done(text, jsonb, jsonb);

-- Retire a product: the human's own login with no `unit`, or the runtime's reconciler login acting for
-- `unit` ({run, instance}; `_retire_caller`). State 'retired', its reason kept, one `retire` event (reason,
-- previous state, every object it recorded, the pointer move, `by`: the unit or null), and its object rows
-- moved into `retired_object` under that event. A unit's retire of a product the human ingested
-- (`toolkit_commit` 'human-ingest') is refused: it cannot be made again; so is a unit's retire of a
-- product the reconciler found nondeterministic: the human decides it (review F3). Refused as well: a blank reason,
-- an unknown or already retired product, a live claim (an expired claim may be retired: its owner's late
-- commit or fail, and the reconciler's adopt_orphan, all need the claimed state). When the product is
-- current for its (bucket, kind, subject), the pointer moves in the same transaction to `replacement` (a
-- verified, unflagged other product of that group, or NULL), compared-and-swapped on `expected_seq`: on a
-- mismatch nothing changes and {status: mismatch, current} comes back. The move is a history row and a
-- `move_current` event, never a human override.
-- Returns {status: retired, recipe_hash, previous_state, objects, pointer: {...} | null, by}.
CREATE FUNCTION catalog.retire(hash text, reason text, replacement text, expected_seq bigint, unit jsonb DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
DECLARE
  p catalog.product;
  q catalog.product;
  c catalog.current;
  why text;
  moved jsonb := NULL;
  held jsonb;
  ev bigint;
BEGIN
  PERFORM catalog._retire_caller('retire', unit);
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
  IF unit IS NOT NULL AND p.state = 'nondeterministic' THEN
    RAISE EXCEPTION 'retire refused: the reconciler found product % nondeterministic, so the human decides what becomes of it',
      retire.hash USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF unit IS NOT NULL AND p.toolkit_commit = 'human-ingest' THEN
    RAISE EXCEPTION 'retire refused: product % was ingested by the human, so no tool makes it again; the human retires it',
      retire.hash USING ERRCODE = 'invalid_parameter_value';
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
    why := format('product %s retired by %s: %s', retire.hash,
                  CASE WHEN unit IS NULL THEN 'the human'
                       ELSE format('%s of run %s', unit ->> 'instance', unit ->> 'run') END, retire.reason);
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
  held := catalog._objects(retire.hash);
  INSERT INTO catalog.event (action, recipe_hash, detail)
  VALUES ('retire', retire.hash, jsonb_build_object('reason', retire.reason, 'previous_state', p.state,
          'objects', held, 'pointer', moved, 'by', unit))
  RETURNING id INTO ev;
  PERFORM catalog._move_retired(retire.hash, ev);
  RETURN jsonb_build_object('status', 'retired', 'recipe_hash', retire.hash, 'previous_state', p.state,
                            'objects', held, 'pointer', moved, 'by', unit);
END $$;

-- Record that a retired product's bytes are deleted: one `retire.deleted` event naming the versions
-- deleted and those already gone. The caller is the one its latest retire's kind names (`by` null: the
-- human's own login; a unit: the runtime's reconciler login, `unit` given; 42501 otherwise). Refuses a
-- product that is not retired, or whose deletion is already recorded after its latest retire.
CREATE FUNCTION catalog.retire_done(hash text, deleted jsonb, absent jsonb, unit jsonb DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
DECLARE
  latest record;
BEGIN
  PERFORM catalog._retire_caller('retire_done', unit);
  PERFORM FROM catalog.product pr WHERE pr.recipe_hash = retire_done.hash AND pr.state = 'retired' FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'retire_done refused: product % is not retired', retire_done.hash
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  SELECT * INTO latest FROM catalog._latest_retire(retire_done.hash);
  IF (latest.unit IS NULL) <> (unit IS NULL) THEN
    RAISE EXCEPTION 'retire_done refused: product % was retired by %; its deletion is recorded by %',
      retire_done.hash, CASE WHEN latest.unit IS NULL THEN 'the human' ELSE 'a unit' END,
      CASE WHEN latest.unit IS NULL THEN 'the human''s own login' ELSE 'the runtime''s reconciler login' END
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF catalog._retire_deleted(retire_done.hash) THEN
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

-- The upgrade: the rows of every product retired under version 2 move under its latest `retire` event.
SELECT catalog._move_retired(p.recipe_hash, (catalog._latest_retire(p.recipe_hash)).id)
  FROM catalog.product p WHERE p.state = 'retired' ORDER BY p.recipe_hash;

REVOKE ALL ON FUNCTION catalog.object_change() FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog._move_retired(text, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog._as_reconciler() FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog._retire_caller(text, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog._latest_retire(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog._retire_deleted(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog.retire(text, text, text, bigint, jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog.retire_done(text, jsonb, jsonb, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION catalog.retire(text, text, text, bigint, jsonb) TO reconciler;
GRANT EXECUTE ON FUNCTION catalog.retire_done(text, jsonb, jsonb, jsonb) TO reconciler;

RESET ROLE;
