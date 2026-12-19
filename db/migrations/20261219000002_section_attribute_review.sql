-- migrate:up

CREATE OR REPLACE FUNCTION store.claim_scope_for(ids uuid[])
RETURNS TABLE (section_id uuid, feature_id uuid)
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE scope (section_id, feature_id, depth) AS (
        (SELECT s.feature_id, s.feature_id, 0 FROM store.section s WHERE ids IS NULL
         UNION ALL
         SELECT s.feature_id, s.feature_id, 0 FROM unnest(ids) u JOIN store.section s ON s.feature_id = u)
        UNION
        SELECT sc.section_id, l.from_feature_id, sc.depth + 1
        FROM scope sc
        JOIN store.feature_link l ON l.to_feature_id = sc.feature_id
            AND l.relation IN ('same_as', 'split_into') AND l.status = 'confirmed'
        WHERE sc.depth < 20
    )
    SELECT DISTINCT section_id, feature_id FROM scope
$$;

CREATE OR REPLACE FUNCTION store.section_attribute_rows(ids uuid[])
RETURNS SETOF store.section_attribute
LANGUAGE sql STABLE AS $$
    WITH asked AS (
        SELECT s.feature_id FROM store.section s WHERE ids IS NULL
        UNION
        SELECT s.feature_id FROM unnest(ids) u JOIN store.section s ON s.feature_id = u
    ),
    drawn AS (
        SELECT s.feature_id AS section_id
        FROM asked s
        WHERE EXISTS (SELECT 1 FROM store.claim c WHERE c.feature_id = s.feature_id
                      AND c.attribute_key = 'route' AND c.status = 'accepted')
          AND NOT EXISTS (SELECT 1 FROM store.claim c
                          JOIN store.claim_citation cc ON cc.claim_id = c.id AND cc.role = 'map_omits'
                          WHERE c.feature_id = s.feature_id AND c.attribute_key = 'status'
                            AND c.value_text = 'decommissioned')
          AND NOT EXISTS (SELECT 1 FROM store.feature_link l WHERE l.from_feature_id = s.feature_id
                          AND l.status = 'confirmed' AND l.relation IN ('same_as', 'split_into'))
    ),
    own AS (
        SELECT sc.section_id, c.*, sc.feature_id <> sc.section_id AS inherited, false AS from_line
        FROM store.claim_scope_for(ids) sc
        JOIN drawn d ON d.section_id = sc.section_id
        JOIN store.claim c ON c.feature_id = sc.feature_id AND c.status = 'accepted'
        WHERE c.attribute_key <> 'route'
    ),
    has_own AS (
        SELECT DISTINCT section_id, attribute_key FROM own
    ),
    piped AS (
        SELECT sl.section_id, c.*, true AS inherited, true AS from_line
        FROM store.section_line_for(ids) sl
        JOIN drawn d ON d.section_id = sl.section_id
        JOIN store.claim c ON c.feature_id = sl.line_id AND c.status = 'accepted'
        JOIN store.attribute a ON a.key = c.attribute_key AND a.from_line
        LEFT JOIN has_own h ON h.section_id = sl.section_id AND h.attribute_key = c.attribute_key
        WHERE a.cardinality = 'many' OR h.section_id IS NULL
    ),
    dated AS (
        SELECT x.section_id, x.attribute_key, x.value_text, x.value_num, x.value_unit, x.value_feature_id,
               x.id AS claim_id, x.inherited, x.from_line, a.cardinality, a.fixed_for_life,
               CASE WHEN x.value_num IS NOT NULL AND a.units ? x.value_unit
                    THEN round(x.value_num / (a.units ->> x.value_unit)::numeric, 3) END AS value_norm,
               CASE WHEN coalesce(x.start_latest, x.end_earliest) IS NULL THEN daterange(NULL, NULL)
                    ELSE daterange(least(x.start_latest, x.end_earliest),
                                   greatest(x.start_latest, x.end_earliest), '[]') END AS seen,
               CASE WHEN a.fixed_for_life THEN daterange(NULL, NULL)
                    WHEN x.start_earliest > x.end_latest THEN daterange(x.end_latest, x.start_earliest, '[]')
                    ELSE daterange(x.start_earliest, x.end_latest, '[]') END AS may_hold
        FROM (SELECT * FROM own UNION ALL SELECT * FROM piped) x
        JOIN store.attribute a ON a.key = x.attribute_key
    ),
    keyed AS (
        SELECT d.*, coalesce(trim_scale(d.value_norm)::text, d.value_text,
                             trim_scale(d.value_num)::text || coalesce(' ' || d.value_unit, ''),
                             d.value_feature_id::text) AS same
        FROM dated d
    ),
    judged AS (
        SELECT k.section_id, k.claim_id,
               coalesce(bool_or(CASE WHEN k.cardinality = 'many' THEN false
                                     WHEN k.fixed_for_life THEN o.same <> k.same
                                     ELSE o.same <> k.same AND o.seen && k.seen END), false) AS conflict,
               max(lower(o.seen)) FILTER (WHERE k.cardinality = 'one' AND NOT k.fixed_for_life
                                          AND o.same <> k.same AND o.seen << k.seen) AS held_from,
               min(upper(o.seen)) FILTER (WHERE k.cardinality = 'one' AND NOT k.fixed_for_life
                                          AND o.same <> k.same AND o.seen >> k.seen) AS held_to
        FROM keyed k
        LEFT JOIN keyed o ON o.section_id = k.section_id AND o.attribute_key = k.attribute_key
            AND o.from_line = k.from_line AND o.claim_id <> k.claim_id
        GROUP BY k.section_id, k.claim_id
    )
    SELECT k.section_id, k.attribute_key, k.value_text, k.value_num, k.value_unit, k.value_feature_id,
           k.value_norm, k.seen, k.may_hold * daterange(j.held_from, j.held_to), j.conflict, k.claim_id, k.inherited, k.from_line
    FROM keyed k
    JOIN judged j ON j.section_id = k.section_id AND j.claim_id = k.claim_id
$$;

DROP TRIGGER section_attribute_note ON store.claim;
CREATE TRIGGER section_attribute_note AFTER INSERT ON store.claim
    FOR EACH ROW WHEN (NEW.status = 'accepted') EXECUTE FUNCTION store.section_attribute_note_claim();
CREATE TRIGGER section_attribute_note_change AFTER UPDATE OF status, feature_id ON store.claim
    FOR EACH ROW WHEN (OLD.status = 'accepted' OR NEW.status = 'accepted'
                       OR OLD.feature_id IS DISTINCT FROM NEW.feature_id)
    EXECUTE FUNCTION store.section_attribute_note_claim();

CREATE OR REPLACE FUNCTION store.section_attribute_note_citation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        PERFORM store.section_attribute_note(ARRAY(
            SELECT feature_id FROM store.claim WHERE id IN (OLD.claim_id, NEW.claim_id)));
    ELSE
        PERFORM store.section_attribute_note(ARRAY(SELECT feature_id FROM store.claim WHERE id = NEW.claim_id));
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER section_attribute_note_change AFTER UPDATE ON store.claim_citation
    FOR EACH ROW WHEN (OLD.role = 'map_omits' OR NEW.role = 'map_omits')
    EXECUTE FUNCTION store.section_attribute_note_citation();

CREATE OR REPLACE FUNCTION store.section_attribute_note_link() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    l store.feature_link;
BEGIN
    IF TG_OP = 'DELETE' THEN l := OLD; ELSE l := NEW; END IF;
    IF l.relation = 'part_of' THEN
        PERFORM store.section_attribute_note(ARRAY[l.from_feature_id]);
    ELSE
        PERFORM store.section_attribute_note(ARRAY[l.from_feature_id, l.to_feature_id]);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER section_attribute_note_gone AFTER DELETE ON store.feature_link
    FOR EACH ROW WHEN (OLD.relation IN ('same_as', 'split_into', 'part_of'))
    EXECUTE FUNCTION store.section_attribute_note_link();

CREATE OR REPLACE FUNCTION store.section_attribute_upkeep() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    touched  uuid[];
    sections uuid[];
BEGIN
    WITH taken AS (
        DELETE FROM store.section_attribute_touched WHERE txid = txid_current() RETURNING feature_id
    )
    SELECT array_agg(feature_id ORDER BY feature_id) INTO touched FROM taken;
    IF touched IS NULL THEN
        RETURN NULL;
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'claims and links are written at READ COMMITTED, not %: what store keeps of each section is rebuilt from what has committed',
            upper(current_setting('transaction_isolation'));
    END IF;
    PERFORM store.section_attribute_turn();
    sections := store.section_attribute_reach(touched || ARRAY(
        SELECT l.from_feature_id FROM store.feature_link l
        WHERE l.to_feature_id = ANY (touched) AND l.relation = 'part_of' AND l.status = 'confirmed'));
    PERFORM store.section_attribute_rebuild(sections);
    RETURN NULL;
END $$;

ALTER FUNCTION store.section_attribute_note(uuid[]) SECURITY DEFINER SET search_path = pg_catalog, store;
ALTER FUNCTION store.section_attribute_upkeep() SECURITY DEFINER SET search_path = pg_catalog, store;
ALTER FUNCTION store.section_attribute_rebuild(uuid[]) SECURITY DEFINER SET search_path = pg_catalog, store;

DROP INDEX store.section_attribute_seen, store.section_attribute_may_hold;

SELECT store.section_attribute_rebuild(NULL);

-- migrate:down

CREATE INDEX section_attribute_seen ON store.section_attribute USING gist (seen);
CREATE INDEX section_attribute_may_hold ON store.section_attribute USING gist (may_hold);

ALTER FUNCTION store.section_attribute_note(uuid[]) SECURITY INVOKER RESET search_path;
ALTER FUNCTION store.section_attribute_upkeep() SECURITY INVOKER RESET search_path;
ALTER FUNCTION store.section_attribute_rebuild(uuid[]) SECURITY INVOKER RESET search_path;

CREATE OR REPLACE FUNCTION store.section_attribute_upkeep() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    touched  uuid[];
    sections uuid[];
BEGIN
    WITH taken AS (
        DELETE FROM store.section_attribute_touched WHERE txid = txid_current() RETURNING feature_id
    )
    SELECT array_agg(feature_id ORDER BY feature_id) INTO touched FROM taken;
    IF touched IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM store.section_attribute_turn();
    sections := store.section_attribute_reach(touched || ARRAY(
        SELECT l.from_feature_id FROM store.feature_link l
        WHERE l.to_feature_id = ANY (touched) AND l.relation = 'part_of' AND l.status = 'confirmed'));
    PERFORM store.section_attribute_rebuild(sections);
    RETURN NULL;
END $$;

DROP TRIGGER section_attribute_note_gone ON store.feature_link;
CREATE OR REPLACE FUNCTION store.section_attribute_note_link() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.relation = 'part_of' THEN
        PERFORM store.section_attribute_note(ARRAY[NEW.from_feature_id]);
    ELSE
        PERFORM store.section_attribute_note(ARRAY[NEW.from_feature_id, NEW.to_feature_id]);
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER section_attribute_note_change ON store.claim_citation;
CREATE OR REPLACE FUNCTION store.section_attribute_note_citation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM store.section_attribute_note(ARRAY(SELECT feature_id FROM store.claim WHERE id = NEW.claim_id));
    RETURN NULL;
END $$;
DROP TRIGGER section_attribute_note_change ON store.claim;
DROP TRIGGER section_attribute_note ON store.claim;
CREATE TRIGGER section_attribute_note AFTER INSERT OR UPDATE OF status, feature_id ON store.claim
    FOR EACH ROW EXECUTE FUNCTION store.section_attribute_note_claim();

CREATE OR REPLACE FUNCTION store.claim_scope_for(ids uuid[])
RETURNS TABLE (section_id uuid, feature_id uuid)
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE scope (section_id, feature_id, depth) AS (
        SELECT s.feature_id, s.feature_id, 0 FROM store.section s
        WHERE ids IS NULL OR s.feature_id IN (SELECT unnest(ids))
        UNION
        SELECT sc.section_id, l.from_feature_id, sc.depth + 1
        FROM scope sc
        JOIN store.feature_link l ON l.to_feature_id = sc.feature_id
            AND l.relation IN ('same_as', 'split_into') AND l.status = 'confirmed'
        WHERE sc.depth < 20
    )
    SELECT DISTINCT section_id, feature_id FROM scope
$$;

CREATE OR REPLACE FUNCTION store.section_attribute_rows(ids uuid[])
RETURNS SETOF store.section_attribute
LANGUAGE sql STABLE AS $$
    WITH drawn AS (
        SELECT s.feature_id AS section_id
        FROM store.section s
        WHERE (ids IS NULL OR s.feature_id = ANY (ids))
          AND EXISTS (SELECT 1 FROM store.claim c WHERE c.feature_id = s.feature_id
                      AND c.attribute_key = 'route' AND c.status = 'accepted')
          AND NOT EXISTS (SELECT 1 FROM store.removal rm WHERE rm.feature_id = s.feature_id)
          AND NOT EXISTS (SELECT 1 FROM store.feature_link l WHERE l.from_feature_id = s.feature_id
                          AND l.status = 'confirmed' AND l.relation IN ('same_as', 'split_into'))
    ),
    own AS (
        SELECT sc.section_id, c.*, sc.feature_id <> sc.section_id AS inherited, false AS from_line
        FROM store.claim_scope_for(ids) sc
        JOIN drawn d ON d.section_id = sc.section_id
        JOIN store.claim c ON c.feature_id = sc.feature_id AND c.status = 'accepted'
        WHERE c.attribute_key <> 'route'
    ),
    piped AS (
        SELECT sl.section_id, c.*, true AS inherited, true AS from_line
        FROM store.section_line_for(ids) sl
        JOIN drawn d ON d.section_id = sl.section_id
        JOIN store.claim c ON c.feature_id = sl.line_id AND c.status = 'accepted'
            AND c.attribute_key IN ('name', 'owner', 'operator')
        WHERE c.attribute_key = 'owner'
           OR NOT EXISTS (SELECT 1 FROM own o WHERE o.section_id = sl.section_id
                          AND o.attribute_key = c.attribute_key)
    ),
    dated AS (
        SELECT x.section_id, x.attribute_key, x.value_text, x.value_num, x.value_unit, x.value_feature_id,
               x.id AS claim_id, x.inherited, x.from_line, a.cardinality, a.fixed_for_life,
               CASE WHEN x.value_num IS NOT NULL
                    THEN store.value_norm(x.attribute_key, x.value_num, x.value_unit) END AS value_norm,
               CASE WHEN coalesce(x.start_latest, x.end_earliest) IS NULL THEN daterange(NULL, NULL)
                    ELSE daterange(least(x.start_latest, x.end_earliest),
                                   greatest(x.start_latest, x.end_earliest), '[]') END AS seen,
               CASE WHEN a.fixed_for_life THEN daterange(NULL, NULL)
                    WHEN x.start_earliest > x.end_latest THEN daterange(x.end_latest, x.start_earliest, '[]')
                    ELSE daterange(x.start_earliest, x.end_latest, '[]') END AS may_hold
        FROM (SELECT * FROM own UNION ALL SELECT * FROM piped) x
        JOIN store.attribute a ON a.key = x.attribute_key
    ),
    keyed AS (
        SELECT d.*, coalesce(d.value_norm::text, d.value_text,
                             trim_scale(d.value_num)::text || coalesce(' ' || d.value_unit, ''),
                             d.value_feature_id::text) AS same
        FROM dated d
    ),
    judged AS (
        SELECT k.section_id, k.claim_id,
               coalesce(bool_or(CASE WHEN k.cardinality = 'many' THEN false
                                     WHEN k.fixed_for_life THEN k.value_norm <> o.value_norm
                                     ELSE o.same <> k.same AND o.seen && k.seen END), false) AS conflict,
               max(lower(o.seen)) FILTER (WHERE k.cardinality = 'one' AND NOT k.fixed_for_life
                                          AND o.same <> k.same AND o.seen << k.seen) AS held_from,
               min(upper(o.seen)) FILTER (WHERE k.cardinality = 'one' AND NOT k.fixed_for_life
                                          AND o.same <> k.same AND o.seen >> k.seen) AS held_to
        FROM keyed k
        LEFT JOIN keyed o ON o.section_id = k.section_id AND o.attribute_key = k.attribute_key
            AND o.from_line = k.from_line AND o.claim_id <> k.claim_id
        GROUP BY k.section_id, k.claim_id
    )
    SELECT k.section_id, k.attribute_key, k.value_text, k.value_num, k.value_unit, k.value_feature_id,
           k.value_norm, k.seen, k.may_hold * daterange(j.held_from, j.held_to), j.conflict, k.claim_id, k.inherited, k.from_line
    FROM keyed k
    JOIN judged j ON j.section_id = k.section_id AND j.claim_id = k.claim_id
$$;

SELECT store.section_attribute_rebuild(NULL);
