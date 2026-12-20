-- migrate:up

-- Which line a section is in, as one function: the newest confirmed `part_of` among the
-- section and the features it takes claims from (store.claim_scope_for), the rule
-- qgis.sections has always used. The layer now calls it, and so does anything else that
-- needs a section's line, so they cannot disagree. Given NULL, every section; a section in
-- no line has no row. What the map shows does not change.
CREATE FUNCTION store.section_line_for(ids uuid[])
RETURNS TABLE (section_id uuid, line_id uuid)
LANGUAGE sql STABLE AS $$
    SELECT DISTINCT ON (sc.section_id) sc.section_id, l.to_feature_id
    FROM store.claim_scope_for(ids) sc
    JOIN store.feature_link l ON l.from_feature_id = sc.feature_id AND l.relation = 'part_of'
        AND l.status = 'confirmed'
    ORDER BY sc.section_id, l.created_at DESC, l.id DESC
$$;

CREATE OR REPLACE VIEW qgis.sections AS
WITH all_rows AS MATERIALIZED (
    WITH base AS (
        SELECT ds.section_id, ds.geom, f.label, f.network, d.existed_from, d.existed_to,
               d.time_start, d.time_end, d.date_conflict
        FROM store.drawn_section ds
        JOIN store.feature f ON f.id = ds.section_id
        JOIN store.section_dates d ON d.section_id = ds.section_id
    ),
    whole_end AS (   -- proposed same_as: the whole section, earliest proposed end
        SELECT DISTINCT ON (section_id) section_id, existed_to, time_end
        FROM store.proposed_end WHERE relation = 'same_as'
        ORDER BY section_id, time_end
    ),
    cuts AS (
        SELECT section_id, ST_Union(removal_geom) AS removals
        FROM store.proposed_end WHERE relation = 'overlaps' GROUP BY section_id
    ),
    rows AS MATERIALIZED (
        -- the section, minus any proposed cut pieces
        SELECT b.section_id AS row_id, b.section_id,
               CASE WHEN c.removals IS NULL THEN b.geom ELSE store.away(b.geom, c.removals) END AS geom,
               b.label, b.network, b.existed_from,
               coalesce(b.existed_to, w.existed_to) AS existed_to,
               b.time_start,
               coalesce(b.time_end, w.time_end) AS time_end,
               CASE WHEN b.time_end IS NOT NULL THEN 'confirmed'
                    WHEN w.time_end IS NOT NULL THEN 'proposed' END AS end_status,
               b.date_conflict
        FROM base b
        LEFT JOIN whole_end w ON w.section_id = b.section_id
        LEFT JOIN cuts c ON c.section_id = b.section_id
        UNION ALL
        -- each proposed cut piece, ending as its removal says
        SELECT p.link_id, b.section_id, store.near(b.geom, p.removal_geom),
               b.label, b.network, b.existed_from,
               coalesce(b.existed_to, p.existed_to),
               b.time_start,
               coalesce(b.time_end, p.time_end),
               CASE WHEN b.time_end IS NOT NULL THEN 'confirmed' ELSE 'proposed' END,
               b.date_conflict
        FROM base b
        JOIN store.proposed_end p ON p.section_id = b.section_id AND p.relation = 'overlaps'
    ),
    line_of AS (
        SELECT section_id, line_id FROM store.section_line_for(NULL)
    ),
    diameter_of AS (
        SELECT sc.section_id,
               string_agg(DISTINCT c.value_num::text || coalesce(' ' || c.value_unit, ''), '; ') AS diameter
        FROM store.claim_scope sc
        JOIN store.claim c ON c.feature_id = sc.feature_id AND c.attribute_key = 'diameter' AND c.status = 'accepted'
        GROUP BY sc.section_id
    ),
    candidates AS (
        SELECT DISTINCT feature_id FROM store.claim WHERE status = 'candidate'
    )
    SELECT r.row_id, r.section_id,
           ST_Multi(ST_CollectionExtract(r.geom, 2))::geometry(MultiLineString, 4326) AS geom,
           r.label, r.network, r.existed_from, r.existed_to, r.time_start, r.time_end,
           r.end_status, r.date_conflict, lo.line_id, d.diameter,
           (ca.feature_id IS NOT NULL) AS has_candidates
    FROM rows r
    LEFT JOIN line_of lo ON lo.section_id = r.section_id
    LEFT JOIN diameter_of d ON d.section_id = r.section_id
    LEFT JOIN candidates ca ON ca.feature_id = r.section_id
    WHERE NOT ST_IsEmpty(ST_CollectionExtract(r.geom, 2))
)
SELECT * FROM all_rows;

-- migrate:down

CREATE OR REPLACE VIEW qgis.sections AS
WITH all_rows AS MATERIALIZED (
    WITH base AS (
        SELECT ds.section_id, ds.geom, f.label, f.network, d.existed_from, d.existed_to,
               d.time_start, d.time_end, d.date_conflict
        FROM store.drawn_section ds
        JOIN store.feature f ON f.id = ds.section_id
        JOIN store.section_dates d ON d.section_id = ds.section_id
    ),
    whole_end AS (   -- proposed same_as: the whole section, earliest proposed end
        SELECT DISTINCT ON (section_id) section_id, existed_to, time_end
        FROM store.proposed_end WHERE relation = 'same_as'
        ORDER BY section_id, time_end
    ),
    cuts AS (
        SELECT section_id, ST_Union(removal_geom) AS removals
        FROM store.proposed_end WHERE relation = 'overlaps' GROUP BY section_id
    ),
    rows AS MATERIALIZED (
        -- the section, minus any proposed cut pieces
        SELECT b.section_id AS row_id, b.section_id,
               CASE WHEN c.removals IS NULL THEN b.geom ELSE store.away(b.geom, c.removals) END AS geom,
               b.label, b.network, b.existed_from,
               coalesce(b.existed_to, w.existed_to) AS existed_to,
               b.time_start,
               coalesce(b.time_end, w.time_end) AS time_end,
               CASE WHEN b.time_end IS NOT NULL THEN 'confirmed'
                    WHEN w.time_end IS NOT NULL THEN 'proposed' END AS end_status,
               b.date_conflict
        FROM base b
        LEFT JOIN whole_end w ON w.section_id = b.section_id
        LEFT JOIN cuts c ON c.section_id = b.section_id
        UNION ALL
        -- each proposed cut piece, ending as its removal says
        SELECT p.link_id, b.section_id, store.near(b.geom, p.removal_geom),
               b.label, b.network, b.existed_from,
               coalesce(b.existed_to, p.existed_to),
               b.time_start,
               coalesce(b.time_end, p.time_end),
               CASE WHEN b.time_end IS NOT NULL THEN 'confirmed' ELSE 'proposed' END,
               b.date_conflict
        FROM base b
        JOIN store.proposed_end p ON p.section_id = b.section_id AND p.relation = 'overlaps'
    ),
    scoped AS (
        SELECT sc.section_id, c.attribute_key, c.value_num, c.value_unit, l.to_feature_id AS line_id, l.created_at
        FROM store.claim_scope sc
        LEFT JOIN store.claim c ON c.feature_id = sc.feature_id AND c.attribute_key = 'diameter' AND c.status = 'accepted'
        LEFT JOIN store.feature_link l ON l.from_feature_id = sc.feature_id AND l.relation = 'part_of'
            AND l.status = 'confirmed'
    ),
    line_of AS (
        SELECT DISTINCT ON (section_id) section_id, line_id FROM scoped WHERE line_id IS NOT NULL
        ORDER BY section_id, created_at DESC
    ),
    diameter_of AS (
        SELECT section_id, string_agg(DISTINCT value_num::text || coalesce(' ' || value_unit, ''), '; ') AS diameter
        FROM scoped WHERE value_num IS NOT NULL GROUP BY section_id
    ),
    candidates AS (
        SELECT DISTINCT feature_id FROM store.claim WHERE status = 'candidate'
    )
    SELECT r.row_id, r.section_id,
           ST_Multi(ST_CollectionExtract(r.geom, 2))::geometry(MultiLineString, 4326) AS geom,
           r.label, r.network, r.existed_from, r.existed_to, r.time_start, r.time_end,
           r.end_status, r.date_conflict, lo.line_id, d.diameter,
           (ca.feature_id IS NOT NULL) AS has_candidates
    FROM rows r
    LEFT JOIN line_of lo ON lo.section_id = r.section_id
    LEFT JOIN diameter_of d ON d.section_id = r.section_id
    LEFT JOIN candidates ca ON ca.feature_id = r.section_id
    WHERE NOT ST_IsEmpty(ST_CollectionExtract(r.geom, 2))
)
SELECT * FROM all_rows;

DROP FUNCTION store.section_line_for;
