-- migrate:up

-- The sections layer's diameter, from what store keeps of each section
-- (store.section_attribute): a number in inches whatever unit the sources gave, so QGIS can
-- sort, filter and style by it, with `diameter_unit` saying the unit and `diameter_conflict`
-- set when two accepted sizes disagree. A diameter that disagrees is left blank: the map
-- does not draw a width picked from claims that disagree, and Identify still lists them all
-- (qgis.claims). The size as each source gave it stays in qgis.claims and the section
-- summary. `diameter` keeps its place; the two new fields come after `has_candidates`, so
-- the style's field indexes hold. A column's type cannot change in place, so the view is
-- made again.

DROP VIEW qgis.sections;

CREATE VIEW qgis.sections AS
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
    rows AS (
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
    -- the size store keeps, in inches; none when two sizes disagree
    diameter_of AS (
        SELECT section_id, bool_or(conflict) AS diameter_conflict,
               CASE WHEN bool_or(conflict) THEN NULL ELSE min(value_norm) END AS diameter
        FROM store.section_attribute WHERE attribute_key = 'diameter' GROUP BY section_id
    ),
    candidates AS (
        SELECT DISTINCT feature_id FROM store.claim WHERE status = 'candidate'
    )
    SELECT r.row_id, r.section_id,
           ST_Multi(ST_CollectionExtract(r.geom, 2))::geometry(MultiLineString, 4326) AS geom,
           r.label, r.network, r.existed_from, r.existed_to, r.time_start, r.time_end,
           r.end_status, r.date_conflict, lo.line_id, d.diameter,
           (ca.feature_id IS NOT NULL) AS has_candidates,
           CASE WHEN d.diameter IS NOT NULL
                THEN (SELECT base_unit FROM store.attribute WHERE key = 'diameter') END AS diameter_unit,
           coalesce(d.diameter_conflict, false) AS diameter_conflict
    FROM rows r
    LEFT JOIN line_of lo ON lo.section_id = r.section_id
    LEFT JOIN diameter_of d ON d.section_id = r.section_id
    LEFT JOIN candidates ca ON ca.feature_id = r.section_id
    WHERE NOT ST_IsEmpty(ST_CollectionExtract(r.geom, 2))
)
SELECT * FROM all_rows;

-- migrate:down

DROP VIEW qgis.sections;

CREATE VIEW qgis.sections AS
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
    rows AS (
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
