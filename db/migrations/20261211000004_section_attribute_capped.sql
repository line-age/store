-- migrate:up

-- When a value may have held, capped by its neighbours (line-age/store#18, "Dates"): for a
-- one-valued attribute that can change, a value may have held only until a different value
-- was seen after it, and only from when a different value was seen before it. A 1937 sheet's
-- operator and a 1945 sheet's: the first may have held until the end of 1945, the second
-- from the start of 1937. Owners (many at once) and sizes (fixed for life) are not capped;
-- an undated value neither caps nor is capped; a line's rows cap only each other. Only the
-- rows function changes, so the upkeep and the rebuild pick it up.

CREATE OR REPLACE FUNCTION store.section_attribute_rows(ids uuid[])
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
                                     ELSE o.same <> k.same AND o.seen && k.seen END), false) AS conflict,
               -- a one-valued attribute that can change: a different value seen wholly
               -- before this one's sighting may have held until it, and one seen wholly
               -- after from it. An undated row's sighting overlaps every other.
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

-- migrate:down

CREATE OR REPLACE FUNCTION store.section_attribute_rows(ids uuid[])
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

SELECT store.section_attribute_rebuild(NULL);
