-- The store catalog, version 4 (on top of catalog_3.sql): a flag, an object row and a retired row record
-- the generation (the production of the recipe) they belong to.
--
-- Applied by `auto_research.store.catalog.apply_schema` after catalog.sql, catalog_2.sql and catalog_3.sql
-- on a fresh install, and alone on a version-3 catalog (the upgrade). Every statement here leaves a
-- version-3 catalog and a fresh one the same.
--
-- A production that gave up is stamped `failed` by the runtime; a later production of the same recipe
-- that commits is another generation. A flag stamped for generation 1 or 2 therefore says nothing about
-- generation 3's bytes: the pointer rules read the flags of the product's own generation, and a reader
-- reads the flags of the generation that recorded the version it read (`object.generation`). The
-- human's clear covers the flag on every generation up to now.

SET ROLE owner;

-- The generation the latest claim event of recipe `hash` at or before event `event` names: a first claim
-- 1, any later production (or a renewal, which continues one) the generation its event records. NULL when
-- no claim precedes the event.
CREATE FUNCTION catalog.generation_at(hash text, event bigint) RETURNS integer LANGUAGE sql STABLE AS $$
  SELECT CASE WHEN e.action = 'claim' THEN 1 ELSE (e.detail ->> 'generation')::integer END
    FROM catalog.event e
   WHERE e.recipe_hash = generation_at.hash AND e.id <= generation_at.event
     AND e.action IN ('claim', 'claim.retry', 'claim.takeover', 'claim.restart', 'claim.reproduce', 'claim.renew')
   ORDER BY e.id DESC LIMIT 1
$$;

ALTER TABLE catalog.product_flag ADD COLUMN generation integer;
ALTER TABLE catalog.object ADD COLUMN generation integer;
ALTER TABLE catalog.retired_object ADD COLUMN generation integer;

-- The upgrade: each row's generation from the events that wrote it, the append-only row triggers off for
-- this backfill only. A stamp: the generation of its `stamp_flags` event (same product, receipt and flag,
-- the earliest); an object row: of its product's latest commit or adoption; a retired row: of its
-- product's latest commit or adoption before the retire that moved it. A row with no such event stops the
-- upgrade: its generation is not guessed.
ALTER TABLE catalog.product_flag DISABLE TRIGGER product_flag_append_only;
ALTER TABLE catalog.object DISABLE TRIGGER object_immutable;
ALTER TABLE catalog.retired_object DISABLE TRIGGER retired_object_append_only;
UPDATE catalog.product_flag f
   SET generation = catalog.generation_at(f.recipe_hash,
         (SELECT min(e.id) FROM catalog.event e WHERE e.action = 'stamp_flags' AND e.recipe_hash = f.recipe_hash
             AND e.detail ->> 'receipt' = f.receipt AND e.detail -> 'flags' ? f.flag))
 WHERE f.action = 'stamp';
UPDATE catalog.object o
   SET generation = catalog.generation_at(o.recipe_hash,
         (SELECT max(e.id) FROM catalog.event e WHERE e.action IN ('commit', 'adopt_orphan')
             AND e.recipe_hash = o.recipe_hash));
UPDATE catalog.retired_object r
   SET generation = catalog.generation_at(r.recipe_hash,
         (SELECT max(e.id) FROM catalog.event e WHERE e.action IN ('commit', 'adopt_orphan')
             AND e.recipe_hash = r.recipe_hash AND e.id < r.retire_event));
DO $$
DECLARE
  missing text;
BEGIN
  SELECT string_agg(x, '; ') INTO missing FROM (
    SELECT format('product_flag %s (%s, %s, %s)', f.id, f.recipe_hash, f.flag, f.receipt) x
      FROM catalog.product_flag f WHERE f.action = 'stamp' AND f.generation IS NULL
    UNION ALL
    SELECT format('object %s (%s, %s)', o.id, o.recipe_hash, o.key) FROM catalog.object o WHERE o.generation IS NULL
    UNION ALL
    SELECT format('retired_object %s (%s, %s)', r.id, r.recipe_hash, r.key)
      FROM catalog.retired_object r WHERE r.generation IS NULL) rows;
  IF missing IS NOT NULL THEN
    RAISE EXCEPTION 'catalog upgrade to version 4 refused: no event names the generation of %', missing
      USING ERRCODE = 'data_exception';
  END IF;
END $$;
ALTER TABLE catalog.product_flag ENABLE TRIGGER product_flag_append_only;
ALTER TABLE catalog.object ENABLE TRIGGER object_immutable;
ALTER TABLE catalog.retired_object ENABLE TRIGGER retired_object_append_only;

-- A stamp names the generation it is for; a clear names none (it covers every generation).
ALTER TABLE catalog.product_flag DROP CONSTRAINT product_flag_check;
ALTER TABLE catalog.product_flag ADD CONSTRAINT product_flag_check CHECK (
  (action = 'stamp' AND receipt IS NOT NULL AND reason IS NULL AND generation IS NOT NULL AND generation >= 1)
  OR (action = 'cleared' AND reason IS NOT NULL AND btrim(reason) <> '' AND receipt IS NULL AND generation IS NULL));
ALTER TABLE catalog.product_flag DROP CONSTRAINT product_flag_recipe_hash_flag_receipt_key;
ALTER TABLE catalog.product_flag ADD CONSTRAINT product_flag_recipe_hash_generation_flag_receipt_key
  UNIQUE (recipe_hash, generation, flag, receipt);
-- the generation that recorded the version (commit or adopt_orphan); a retire keeps it
ALTER TABLE catalog.object ALTER COLUMN generation SET NOT NULL,
  ADD CONSTRAINT object_generation_check CHECK (generation > 0);
ALTER TABLE catalog.retired_object ALTER COLUMN generation SET NOT NULL,
  ADD CONSTRAINT retired_object_generation_check CHECK (generation > 0);

-- The flags that count: per (product, generation, flag), the latest stamp, unless a `cleared` row of that
-- (product, flag) follows it.
DROP VIEW catalog.live_flag;
CREATE VIEW catalog.live_flag AS
  SELECT s.recipe_hash, s.generation, s.flag, s.receipt, s.stamped_by, s.stamped_at
    FROM (SELECT DISTINCT ON (recipe_hash, generation, flag) * FROM catalog.product_flag
           WHERE action = 'stamp' ORDER BY recipe_hash, generation, flag, id DESC) s
   WHERE NOT EXISTS (SELECT FROM catalog.product_flag c WHERE c.recipe_hash = s.recipe_hash AND c.flag = s.flag
                        AND c.action = 'cleared' AND c.id > s.id);
GRANT SELECT ON catalog.live_flag TO reader;

-- Records a product's objects (catalog.sql's, with one change: each row records the product's generation).
CREATE OR REPLACE FUNCTION catalog._insert_objects(hash text, objects jsonb, creator text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  o jsonb;
BEGIN
  IF objects IS NULL OR jsonb_typeof(objects) <> 'array' OR jsonb_array_length(objects) = 0 THEN
    RAISE EXCEPTION 'objects is a non-empty list of {store, bucket, key, version_id, sha256, size}'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  -- one bucket (of one store) per product: its current pointer is keyed by that bucket
  IF (SELECT count(DISTINCT (e ->> 'store', e ->> 'bucket')) FROM jsonb_array_elements(objects) e) > 1 THEN
    RAISE EXCEPTION 'a product''s objects lie in one bucket of one store; these name %',
      (SELECT string_agg(DISTINCT (e ->> 'store') || '/' || (e ->> 'bucket'), ', ') FROM jsonb_array_elements(objects) e)
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  FOR o IN SELECT * FROM jsonb_array_elements(objects) LOOP
    IF jsonb_typeof(o) <> 'object'
       OR (SELECT array_agg(x ORDER BY x COLLATE "C") FROM jsonb_object_keys(o) x)
          IS DISTINCT FROM ARRAY['bucket', 'key', 'sha256', 'size', 'store', 'version_id']
       OR EXISTS (SELECT FROM jsonb_each(o) e
                  WHERE e.key <> 'size' AND (jsonb_typeof(e.value) <> 'string' OR btrim(e.value #>> '{}') = ''))
       OR jsonb_typeof(o -> 'size') <> 'number' OR o ->> 'size' !~ '^[0-9]+$'
       OR o ->> 'sha256' !~ '^[0-9a-f]{64}$' THEN
      RAISE EXCEPTION 'object % is {store, bucket, key, version_id, sha256 (64 hex), size (bytes)}', o
        USING ERRCODE = 'invalid_parameter_value';
    END IF;
    BEGIN
      INSERT INTO catalog.object (store, bucket, key, version_id, sha256, size, recipe_hash, created_by, generation)
      VALUES (o ->> 'store', o ->> 'bucket', o ->> 'key', o ->> 'version_id', o ->> 'sha256',
              (o ->> 'size')::bigint, hash, creator,
              (SELECT p.generation FROM catalog.product p WHERE p.recipe_hash = hash));
    EXCEPTION WHEN unique_violation THEN
      RAISE EXCEPTION 'object %/%/% version % is already recorded',
        o ->> 'store', o ->> 'bucket', o ->> 'key', o ->> 'version_id' USING ERRCODE = 'unique_violation';
    END;
  END LOOP;
  UPDATE catalog.product p SET bucket = objects -> 0 ->> 'bucket' WHERE p.recipe_hash = hash;
END $$;

-- Moves product `hash`'s object rows into `retired_object` under retire event `ev` (catalog_3.sql's, with
-- one change: each row keeps its generation).
CREATE OR REPLACE FUNCTION catalog._move_retired(hash text, ev bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO catalog.retired_object (store, bucket, key, version_id, sha256, size, recipe_hash, created_by,
                                      created_at, retire_event, generation)
  SELECT o.store, o.bucket, o.key, o.version_id, o.sha256, o.size, o.recipe_hash, o.created_by, o.created_at, ev,
         o.generation
    FROM catalog.object o WHERE o.recipe_hash = hash ORDER BY o.id;
  PERFORM set_config('catalog.retiring', hash, true);
  DELETE FROM catalog.object o WHERE o.recipe_hash = hash;
  PERFORM set_config('catalog.retiring', '', true);
END $$;

-- Move a (bucket, kind, subject)'s pointer off `hash` when it points there: back to the latest product in its
-- history that is still verified and carries no live flag on its own generation (catalog.live_flag), or
-- to NULL; one history row and one event. Called by verify (a failed check) and stamp_flags (a blocking
-- flag on the product's own generation).
CREATE OR REPLACE FUNCTION catalog._demote(hash text, why text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  c catalog.current;
  back text;
BEGIN
  SELECT * INTO c FROM catalog.current cur WHERE cur.recipe_hash = hash FOR UPDATE;
  IF NOT FOUND THEN
    RETURN;
  END IF;
  SELECT hh.recipe_hash INTO back
    FROM catalog.current_history hh JOIN catalog.product q ON q.recipe_hash = hh.recipe_hash
   WHERE hh.bucket = c.bucket AND hh.kind = c.kind AND hh.subject = c.subject AND q.state = 'verified'
     AND q.recipe_hash <> hash
     AND NOT EXISTS (SELECT FROM catalog.live_flag f WHERE f.recipe_hash = q.recipe_hash
                        AND f.generation = q.generation)
   ORDER BY hh.seq DESC LIMIT 1;
  UPDATE catalog.current cur
     SET recipe_hash = back, seq = c.seq + 1, moved_by = catalog._authenticated(), moved_at = now(), reason = why,
         human_override = false
   WHERE cur.bucket = c.bucket AND cur.kind = c.kind AND cur.subject = c.subject;
  INSERT INTO catalog.current_history (bucket, kind, subject, seq, recipe_hash, previous, moved_by, moved_at, reason)
  VALUES (c.bucket, c.kind, c.subject, c.seq + 1, back, hash, catalog._authenticated(), now(), why);
  PERFORM catalog._log('move_current', back, jsonb_build_object('bucket', c.bucket, 'kind', c.kind, 'subject', c.subject,
                       'seq', c.seq + 1, 'previous', hash, 'reason', why));
END $$;

-- Point (bucket, kind, subject) at a verified product of that bucket (catalog.sql's, with one change: the
-- flags that keep the reconciler off a product are those of its own generation).
CREATE OR REPLACE FUNCTION catalog.move_current(bucket text, kind text, subject text, hash text, expected_seq bigint,
                                                reason text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
DECLARE
  me text := catalog._authenticated();  -- the login that authenticated, never an impersonation
  p catalog.product;
  c catalog.current;
  previous text;
  moved boolean := false;
  human boolean := catalog._as_human();
BEGIN
  IF coalesce(move_current.reason, '') = '' THEN
    RAISE EXCEPTION 'move_current refused: give the reason' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  -- FOR SHARE: a verify demoting this product finishes first, or waits until this move commits
  SELECT * INTO p FROM catalog.product WHERE product.recipe_hash = hash FOR SHARE;
  IF NOT FOUND OR p.state <> 'verified' THEN
    RAISE EXCEPTION 'move_current refused: recipe % is %; only a verified product becomes current',
      hash, coalesce(p.state, 'unknown') USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF p.bucket IS DISTINCT FROM move_current.bucket OR p.kind <> move_current.kind
     OR p.subject <> move_current.subject THEN
    RAISE EXCEPTION 'move_current refused: recipe % is a product of (%, %, %), not (%, %, %)',
      hash, p.bucket, p.kind, p.subject, move_current.bucket, move_current.kind, move_current.subject
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  -- Only the human's own login moves a pointer onto a product carrying a live flag on its own generation
  -- (catalog.live_flag): never the reconciler, nor the runtime's superuser admin. A stamp landing
  -- meanwhile has finished (stamp_flags locks the product FOR UPDATE).
  IF EXISTS (SELECT FROM catalog.live_flag f WHERE f.recipe_hash = hash AND f.generation = p.generation)
     AND NOT catalog._as_human() THEN
    RAISE EXCEPTION 'move_current refused: recipe % carries flags from the call that made it; only the human''s own login moves onto it', hash
      USING ERRCODE = 'invalid_parameter_value';
  END IF;

  IF expected_seq = 0 THEN
    BEGIN
      INSERT INTO catalog.current (bucket, kind, subject, recipe_hash, seq, moved_by, moved_at, reason, human_override)
      VALUES (move_current.bucket, move_current.kind, move_current.subject, hash, 1, me, now(), move_current.reason,
              human);
      moved := true;
    EXCEPTION WHEN unique_violation THEN
      moved := false;  -- another mover created the pointer first
    END;
  ELSE
    SELECT * INTO c FROM catalog.current cur
     WHERE cur.bucket = move_current.bucket AND cur.kind = move_current.kind
       AND cur.subject = move_current.subject FOR UPDATE;
    IF FOUND AND c.seq = expected_seq THEN
      previous := c.recipe_hash;
      UPDATE catalog.current cur
         SET recipe_hash = hash, seq = expected_seq + 1, moved_by = me, moved_at = now(),
             reason = move_current.reason, human_override = human
       WHERE cur.bucket = move_current.bucket AND cur.kind = move_current.kind
         AND cur.subject = move_current.subject;
      moved := true;
    END IF;
  END IF;

  SELECT * INTO c FROM catalog.current cur
   WHERE cur.bucket = move_current.bucket AND cur.kind = move_current.kind AND cur.subject = move_current.subject;
  IF NOT moved THEN
    PERFORM catalog._log('move_current.mismatch', hash, jsonb_build_object('bucket', move_current.bucket,
                         'kind', move_current.kind,
                         'subject', move_current.subject, 'expected_seq', expected_seq,
                         'winner_seq', c.seq, 'winner', c.recipe_hash));
    RETURN jsonb_build_object('status', 'mismatch', 'current', CASE WHEN c.seq IS NULL THEN NULL ELSE to_jsonb(c) END);
  END IF;
  INSERT INTO catalog.current_history (bucket, kind, subject, seq, recipe_hash, previous, moved_by, moved_at, reason,
                                       human_override)
  VALUES (move_current.bucket, move_current.kind, move_current.subject, c.seq, hash, previous, me, now(),
          move_current.reason, human);
  PERFORM catalog._log('move_current', hash, jsonb_build_object('bucket', move_current.bucket, 'kind', move_current.kind,
                       'subject', move_current.subject, 'seq', c.seq, 'previous', previous,
                       'reason', move_current.reason));
  RETURN jsonb_build_object('status', 'moved', 'current', to_jsonb(c));
END $$;

-- Retire a product (catalog_3.sql's, with one change: a replacement is unflagged on its own generation).
CREATE OR REPLACE FUNCTION catalog.retire(hash text, reason text, replacement text, expected_seq bigint,
                                          unit jsonb DEFAULT NULL)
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
         OR EXISTS (SELECT FROM catalog.live_flag f WHERE f.recipe_hash = replacement
                       AND f.generation = q.generation) THEN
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

-- Stamp a call receipt's flags on a production `generation` (1 up to the product's generation) of a product
-- that call claimed or committed (catalog.product_flag): one row per flag new for (product, generation,
-- receipt) and one event, and the pointer taken off the product when it is current and the stamp is for
-- its own generation (every stamped flag blocks promotion of that generation); returns how many were new.
-- Refuses an unknown product, a generation it has not made, an empty or unknown flag list and an empty
-- receipt handle.
DROP FUNCTION catalog.stamp_flags(text, text[], text);
CREATE FUNCTION catalog.stamp_flags(hash text, flags text[], receipt text, generation integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE
  added integer;
  made integer;
BEGIN
  -- FOR UPDATE: a move_current of this product (FOR SHARE) finishes first, or waits and sees the stamp
  SELECT p.generation INTO made FROM catalog.product p WHERE p.recipe_hash = hash FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'stamp_flags refused: no product %', hash USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF stamp_flags.generation IS NULL OR stamp_flags.generation < 1 OR stamp_flags.generation > made THEN
    RAISE EXCEPTION 'stamp_flags refused: generation % is not a production product % has made (1 to %)',
      coalesce(stamp_flags.generation::text, 'null'), hash, made USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF coalesce(cardinality(flags), 0) = 0 OR EXISTS (
       SELECT FROM unnest(flags) f WHERE f IS NULL
         OR f NOT IN ('failed', 'synthetic', 'undeclared_write', 'unverified')) THEN
    RAISE EXCEPTION 'stamp_flags refused: flags are one or more of failed, synthetic, undeclared_write, unverified'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF coalesce(receipt, '') = '' THEN
    RAISE EXCEPTION 'stamp_flags refused: name the receipt whose flags these are' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  WITH new AS (
    INSERT INTO catalog.product_flag (recipe_hash, generation, flag, receipt)
    SELECT hash, stamp_flags.generation, f, stamp_flags.receipt FROM (SELECT DISTINCT unnest(flags) AS f) d
    ON CONFLICT (recipe_hash, generation, flag, receipt) DO NOTHING
    RETURNING flag
  )
  SELECT count(*) INTO added FROM new;
  IF added > 0 THEN
    PERFORM catalog._log('stamp_flags', hash, jsonb_build_object('flags', to_jsonb(flags), 'receipt', receipt,
                                                                 'generation', stamp_flags.generation));
    -- a stamp on the product's own production landing after it became current takes the pointer off it
    -- (the promotion rule); a stamp on an earlier production leaves the pointer
    IF stamp_flags.generation = made THEN
      PERFORM catalog._demote(hash, format('current product %s carries %s from %s', hash,
                                           array_to_string(flags, ', '), receipt));
    END IF;
  END IF;
  RETURN added;
END $$;

-- catalog.clear_flag (catalog.sql's) is unchanged: its precondition (the flag live on the product) now
-- reads every generation, and the receipts it covers are every stamp of the flag since the last clear,
-- whatever generation each names; its `cleared` row names no generation.

REVOKE ALL ON FUNCTION catalog.generation_at(text, bigint) FROM PUBLIC;
REVOKE ALL ON FUNCTION catalog.stamp_flags(text, text[], text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION catalog.generation_at(text, bigint) TO reader;
GRANT EXECUTE ON FUNCTION catalog.stamp_flags(text, text[], text, integer) TO reconciler;

RESET ROLE;
