-- migrate:up

-- What store knows of each drawn section, kept as rows so it can be filtered and sorted
-- without walking the claims on every read (line-age/store#18).
--
-- One row per accepted claim that describes a drawn section: its own claims, those of the
-- features it takes claims from (confirmed `same_as` and `split_into`, as
-- store.claim_scope_for), and the name, owner and operator of its line (store.section_line_for).
-- Route claims give none; the route is on the layer already. A line's name or operator
-- gives a row only when the section has none of its own; a line's owners count beside the
-- section's own, as owners are joint. Claims that disagree each keep their row: they are the
-- evidence.
--
-- Each row says:
--
-- - `value_norm`: a quantity in its attribute's base unit (store.value_norm), so 10 in and
--   254 mm sort and compare as one size. NULL for a value with no unit to convert.
-- - `seen`: the dates the source speaks to, from the earlier to the later of
--   `start_latest` and `end_earliest`: all of 1937 for "by 1937", the end of May 1931 for
--   "began May 1931". A claim with neither may have been seen at any time.
-- - `may_hold`: when the value may have held, `start_earliest` to `end_latest`, open where
--   they are NULL. An attribute fixed for a section's life holds for all of it.
-- - `conflict`: another row of the same set disagrees. The section's own rows and its
--   line's rows are two sets, never compared with each other. Many-valued attributes never
--   disagree. One fixed for life (diameter) disagrees with any other size, whatever the
--   dates. Any other one-valued attribute disagrees with a different value seen in
--   overlapping dates. Not the layer's `date_conflict`, which keeps its own meaning.
-- - `claim_id`, `inherited` (the claim is another feature's) and `from_line` (it is the
--   section's line's): where the row came from.
--
-- The rows are derived: they have no history of their own (the claims' covers them), and
-- store.section_attribute_rows works them out from the claims and links alone, so they can
-- always be checked against, or rebuilt from, it.

CREATE TABLE store.section_attribute (
    section_id       uuid NOT NULL,
    attribute_key    text NOT NULL,
    value_text       text,
    value_num        numeric,
    value_unit       text,
    value_feature_id uuid,
    value_norm       numeric,
    seen             daterange NOT NULL,
    may_hold         daterange NOT NULL,
    conflict         boolean NOT NULL,
    claim_id         uuid NOT NULL,
    inherited        boolean NOT NULL,
    from_line        boolean NOT NULL,
    PRIMARY KEY (section_id, claim_id)
);
CREATE INDEX section_attribute_text ON store.section_attribute (attribute_key, value_text);
CREATE INDEX section_attribute_norm ON store.section_attribute (attribute_key, value_norm);
CREATE INDEX section_attribute_seen ON store.section_attribute USING gist (seen);
CREATE INDEX section_attribute_may_hold ON store.section_attribute USING gist (may_hold);

-- Only store.section_attribute_rebuild writes here, as the immutability triggers keep
-- claims from being edited: there are no roles to take the right away from.
CREATE FUNCTION store.section_attribute_kept() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('lineage.section_attribute_rebuild', true) IS DISTINCT FROM 'on' THEN
        RAISE EXCEPTION 'section attributes are kept by store from the claims and links; write those instead';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER section_attribute_kept BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON store.section_attribute
    FOR EACH STATEMENT EXECUTE FUNCTION store.section_attribute_kept();

-- The rows for the sections asked for, or for every section given NULL.
CREATE FUNCTION store.section_attribute_rows(ids uuid[])
RETURNS SETOF store.section_attribute
LANGUAGE sql STABLE AS $$
    WITH drawn AS (   -- as store.drawn_section: an accepted route, not a removal, not merged or split away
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
    -- what a person writes on a line: its name, owner and operator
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
    keyed AS (   -- what two rows compare to be the same value
        SELECT d.*, coalesce(d.value_norm::text, d.value_text,
                             trim_scale(d.value_num)::text || coalesce(' ' || d.value_unit, ''),
                             d.value_feature_id::text) AS same
        FROM dated d
    ),
    judged AS (
        SELECT k.section_id, k.claim_id,
               coalesce(bool_or(CASE WHEN k.cardinality = 'many' THEN false
                                     WHEN k.fixed_for_life THEN k.value_norm <> o.value_norm
                                     ELSE o.same <> k.same AND o.seen && k.seen END), false) AS conflict
        FROM keyed k
        LEFT JOIN keyed o ON o.section_id = k.section_id AND o.attribute_key = k.attribute_key
            AND o.from_line = k.from_line AND o.claim_id <> k.claim_id
        GROUP BY k.section_id, k.claim_id
    )
    SELECT k.section_id, k.attribute_key, k.value_text, k.value_num, k.value_unit, k.value_feature_id,
           k.value_norm, k.seen, k.may_hold, j.conflict, k.claim_id, k.inherited, k.from_line
    FROM keyed k
    JOIN judged j ON j.section_id = k.section_id AND j.claim_id = k.claim_id
$$;

-- Rebuilds take turns: one transaction at a time, until it commits. Each statement after
-- the wait reads what committed while it waited, so a rebuild always starts from every
-- write the one before it saw. One lock for all of them, so no two can wait on each other.
CREATE FUNCTION store.section_attribute_turn() RETURNS void
LANGUAGE sql AS $$
    SELECT pg_advisory_xact_lock(hashtext('store.section_attribute'))
$$;

-- Replace the rows of the sections asked for (every section given NULL) with what
-- store.section_attribute_rows gives now. Safe to run any number of times, also while
-- others write: rebuilds take turns (below), each one reading after the one before it
-- committed.
CREATE FUNCTION store.section_attribute_rebuild(ids uuid[]) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE
    n bigint;
BEGIN
    PERFORM store.section_attribute_turn();
    PERFORM set_config('lineage.section_attribute_rebuild', 'on', true);
    IF ids IS NULL THEN
        DELETE FROM store.section_attribute;
    ELSE
        DELETE FROM store.section_attribute WHERE section_id = ANY (ids);
    END IF;
    INSERT INTO store.section_attribute SELECT * FROM store.section_attribute_rows(ids);
    GET DIAGNOSTICS n = ROW_COUNT;
    PERFORM set_config('lineage.section_attribute_rebuild', 'off', true);
    RETURN n;
END $$;

-- Keeping the rows current ------------------------------------------------------------------
--
-- Once per transaction, at commit, every drawn section the transaction's writes reach is
-- rebuilt whole. Row by row would be wrong: a line traced as gone becomes a removal only
-- when its `map_omits` citation is written, after its claims, and a split writes a piece's
-- route before its link. At commit, a correction's two writes are also done once.
--
-- Row triggers only note the features a write touched. The first firing of the deferred
-- trigger at commit takes every noted feature of the transaction, and later firings find
-- none left.

CREATE UNLOGGED TABLE store.section_attribute_touched (
    txid       bigint NOT NULL DEFAULT txid_current(),
    feature_id uuid NOT NULL,
    PRIMARY KEY (txid, feature_id)
);

CREATE FUNCTION store.section_attribute_note(features uuid[]) RETURNS void
LANGUAGE sql AS $$
    INSERT INTO store.section_attribute_touched (feature_id)
    SELECT DISTINCT f FROM unnest(features) f WHERE f IS NOT NULL
    ON CONFLICT DO NOTHING
$$;

CREATE FUNCTION store.section_attribute_note_claim() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        PERFORM store.section_attribute_note(ARRAY[OLD.feature_id, NEW.feature_id]);
    ELSE
        PERFORM store.section_attribute_note(ARRAY[NEW.feature_id]);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER section_attribute_note AFTER INSERT OR UPDATE OF status, feature_id ON store.claim
    FOR EACH ROW EXECUTE FUNCTION store.section_attribute_note_claim();

-- A `map_omits` citation makes a feature a removal; no other citation changes a row.
CREATE FUNCTION store.section_attribute_note_citation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM store.section_attribute_note(ARRAY(SELECT feature_id FROM store.claim WHERE id = NEW.claim_id));
    RETURN NULL;
END $$;
CREATE TRIGGER section_attribute_note AFTER INSERT ON store.claim_citation
    FOR EACH ROW WHEN (NEW.role = 'map_omits') EXECUTE FUNCTION store.section_attribute_note_citation();

-- A merge or split touches both ends; a membership only its section, so a move never
-- rebuilds every section of either line.
CREATE FUNCTION store.section_attribute_note_link() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.relation = 'part_of' THEN
        PERFORM store.section_attribute_note(ARRAY[NEW.from_feature_id]);
    ELSE
        PERFORM store.section_attribute_note(ARRAY[NEW.from_feature_id, NEW.to_feature_id]);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER section_attribute_note AFTER INSERT OR UPDATE OF status ON store.feature_link
    FOR EACH ROW WHEN (NEW.relation IN ('same_as', 'split_into', 'part_of'))
    EXECUTE FUNCTION store.section_attribute_note_link();

-- The sections whose rows a feature's claims reach: the feature itself if a section, and
-- every section that takes its claims through confirmed `same_as` and `split_into`.
CREATE FUNCTION store.section_attribute_reach(features uuid[]) RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE down (feature_id, depth) AS (
        SELECT f, 0 FROM unnest(features) f
        UNION
        SELECT l.to_feature_id, d.depth + 1
        FROM down d
        JOIN store.feature_link l ON l.from_feature_id = d.feature_id
            AND l.relation IN ('same_as', 'split_into') AND l.status = 'confirmed'
        WHERE d.depth < 20
    )
    SELECT coalesce(array_agg(DISTINCT d.feature_id ORDER BY d.feature_id), '{}')
    FROM down d JOIN store.section s ON s.feature_id = d.feature_id
$$;

CREATE FUNCTION store.section_attribute_upkeep() RETURNS trigger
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
    -- Wait for our turn before reading anything, so two writes that reach the same section
    -- are rebuilt one after the other and the second sees the first's claims.
    PERFORM store.section_attribute_turn();
    -- every member of a line whose own claims changed, and what takes their claims
    sections := store.section_attribute_reach(touched || ARRAY(
        SELECT l.from_feature_id FROM store.feature_link l
        WHERE l.to_feature_id = ANY (touched) AND l.relation = 'part_of' AND l.status = 'confirmed'));
    PERFORM store.section_attribute_rebuild(sections);
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER section_attribute_upkeep AFTER INSERT ON store.section_attribute_touched
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION store.section_attribute_upkeep();

-- Filled after the triggers exist, in the same transaction, so no write can land between
-- the fill and the upkeep.
SELECT store.section_attribute_rebuild(NULL);

-- migrate:down

DROP TRIGGER section_attribute_note ON store.claim;
DROP TRIGGER section_attribute_note ON store.claim_citation;
DROP TRIGGER section_attribute_note ON store.feature_link;
DROP TABLE store.section_attribute_touched;
DROP FUNCTION store.section_attribute_upkeep, store.section_attribute_reach, store.section_attribute_note_link,
              store.section_attribute_note_citation, store.section_attribute_note_claim,
              store.section_attribute_note;
DROP FUNCTION store.section_attribute_rebuild, store.section_attribute_rows;
DROP TABLE store.section_attribute;
DROP FUNCTION store.section_attribute_kept, store.section_attribute_turn;
