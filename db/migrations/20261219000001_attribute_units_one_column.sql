-- migrate:up

SELECT set_config('lineage.agent_id', '00000000-0000-0000-0000-000000000001', true);

ALTER TABLE store.attribute ADD COLUMN from_line boolean NOT NULL DEFAULT false;
UPDATE store.attribute SET from_line = true WHERE key IN ('name', 'owner', 'operator');


ALTER TABLE store.attribute DROP COLUMN units;
ALTER TABLE store.attribute RENAME COLUMN unit_factors TO units;
ALTER TABLE store.attribute RENAME COLUMN min_value TO more_than;

CREATE FUNCTION store.base_unit(attribute text) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT u.key FROM store.attribute a, jsonb_each(a.units) u
    WHERE a.key = attribute AND jsonb_typeof(a.units) = 'object' AND u.value = '1'::jsonb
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
    whole_end AS (
        SELECT DISTINCT ON (section_id) section_id, existed_to, time_end
        FROM store.proposed_end WHERE relation = 'same_as'
        ORDER BY section_id, time_end
    ),
    cuts AS (
        SELECT section_id, ST_Union(removal_geom) AS removals
        FROM store.proposed_end WHERE relation = 'overlaps' GROUP BY section_id
    ),
    rows AS (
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
                THEN store.base_unit('diameter') END AS diameter_unit,
           coalesce(d.diameter_conflict, false) AS diameter_conflict
    FROM rows r
    LEFT JOIN line_of lo ON lo.section_id = r.section_id
    LEFT JOIN diameter_of d ON d.section_id = r.section_id
    LEFT JOIN candidates ca ON ca.feature_id = r.section_id
    WHERE NOT ST_IsEmpty(ST_CollectionExtract(r.geom, 2))
)
SELECT * FROM all_rows;

ALTER TABLE store.attribute DROP COLUMN base_unit;

ALTER TABLE store.attribute
    ADD CONSTRAINT attribute_quantity_only
        CHECK (value_type = 'quantity' OR (units IS NULL AND more_than IS NULL)),
    ADD CONSTRAINT attribute_units
        CHECK (units IS NULL OR (jsonb_typeof(units) = 'object'
                                 AND NOT jsonb_path_exists(units, '$.* ? (@.type() != "number" || @ <= 0)')
                                 AND jsonb_array_length(jsonb_path_query_array(units, '$.* ? (@ == 1)')) = 1)),
    ADD CONSTRAINT attribute_fixed_is_one CHECK (NOT (fixed_for_life AND cardinality = 'many')),
    ADD CONSTRAINT attribute_from_line CHECK (NOT from_line OR feature_kinds @> '{line,section}');

CREATE OR REPLACE FUNCTION store.value_norm(attribute text, value numeric, unit text) RETURNS numeric
LANGUAGE sql STABLE AS $$
    SELECT round(value / (a.units ->> unit)::numeric, 3)
    FROM store.attribute a WHERE a.key = attribute AND a.units ? unit
$$;

CREATE OR REPLACE FUNCTION store.claim_fits_attribute() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    a store.attribute;
    f store.feature;
BEGIN
    SELECT * INTO a FROM store.attribute WHERE key = NEW.attribute_key;
    SELECT * INTO f FROM store.feature WHERE id = NEW.feature_id;
    IF NOT f.kind = ANY (a.feature_kinds) THEN
        RAISE EXCEPTION '% does not apply to a %', a.key, f.kind;
    END IF;
    IF a.networks IS NOT NULL AND NOT f.network = ANY (a.networks) THEN
        RAISE EXCEPTION '% does not apply to the % network', a.key, f.network;
    END IF;
    IF (a.value_type IN ('text', 'enum') AND NEW.value_text IS NULL)
       OR (a.value_type = 'quantity' AND NEW.value_num IS NULL)
       OR (a.value_type = 'geometry' AND NEW.value_geom IS NULL)
       OR (a.value_type = 'feature' AND NEW.value_feature_id IS NULL) THEN
        RAISE EXCEPTION '% needs a % value', a.key, a.value_type;
    END IF;
    IF a.value_type = 'enum' AND NOT NEW.value_text = ANY (a.enum_values) THEN
        RAISE EXCEPTION '% is not a value of % (%)', NEW.value_text, a.key, array_to_string(a.enum_values, ', ');
    END IF;
    IF a.value_type = 'quantity' AND a.units IS NOT NULL
       AND (NEW.value_unit IS NULL OR NOT a.units ? NEW.value_unit) THEN
        RAISE EXCEPTION '% needs a unit, one of (%)', a.key,
            (SELECT string_agg(u, ', ' ORDER BY u) FROM jsonb_object_keys(a.units) u);
    END IF;
    IF a.value_type = 'quantity' AND a.more_than IS NOT NULL AND NEW.value_num <= a.more_than THEN
        RAISE EXCEPTION '% must be more than %', a.key, a.more_than;
    END IF;
    RETURN NEW;
END $$;

-- migrate:down

SELECT set_config('lineage.agent_id', '00000000-0000-0000-0000-000000000001', true);

ALTER TABLE store.attribute
    DROP CONSTRAINT attribute_quantity_only, DROP CONSTRAINT attribute_units,
    DROP CONSTRAINT attribute_fixed_is_one, DROP CONSTRAINT attribute_from_line;

ALTER TABLE store.attribute ADD COLUMN base_unit text;
UPDATE store.attribute a SET base_unit = store.base_unit(a.key) WHERE a.units IS NOT NULL;

CREATE OR REPLACE VIEW qgis.sections AS
WITH all_rows AS MATERIALIZED (
    WITH base AS (
        SELECT ds.section_id, ds.geom, f.label, f.network, d.existed_from, d.existed_to,
               d.time_start, d.time_end, d.date_conflict
        FROM store.drawn_section ds
        JOIN store.feature f ON f.id = ds.section_id
        JOIN store.section_dates d ON d.section_id = ds.section_id
    ),
    whole_end AS (
        SELECT DISTINCT ON (section_id) section_id, existed_to, time_end
        FROM store.proposed_end WHERE relation = 'same_as'
        ORDER BY section_id, time_end
    ),
    cuts AS (
        SELECT section_id, ST_Union(removal_geom) AS removals
        FROM store.proposed_end WHERE relation = 'overlaps' GROUP BY section_id
    ),
    rows AS (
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

ALTER TABLE store.attribute RENAME COLUMN more_than TO min_value;
ALTER TABLE store.attribute RENAME COLUMN units TO unit_factors;
ALTER TABLE store.attribute ADD COLUMN units text[];
UPDATE store.attribute a SET units = ARRAY(SELECT u FROM jsonb_object_keys(a.unit_factors) u ORDER BY u)
WHERE a.unit_factors IS NOT NULL;
ALTER TABLE store.attribute DROP COLUMN from_line;
DROP FUNCTION store.base_unit;

CREATE OR REPLACE FUNCTION store.value_norm(attribute text, value numeric, unit text) RETURNS numeric
LANGUAGE sql STABLE AS $$
    SELECT round(value / (a.unit_factors ->> unit)::numeric, 3)
    FROM store.attribute a WHERE a.key = attribute AND a.unit_factors ? unit
$$;

CREATE OR REPLACE FUNCTION store.claim_fits_attribute() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    a store.attribute;
    f store.feature;
BEGIN
    SELECT * INTO a FROM store.attribute WHERE key = NEW.attribute_key;
    SELECT * INTO f FROM store.feature WHERE id = NEW.feature_id;
    IF NOT f.kind = ANY (a.feature_kinds) THEN
        RAISE EXCEPTION '% does not apply to a %', a.key, f.kind;
    END IF;
    IF a.networks IS NOT NULL AND NOT f.network = ANY (a.networks) THEN
        RAISE EXCEPTION '% does not apply to the % network', a.key, f.network;
    END IF;
    IF (a.value_type IN ('text', 'enum') AND NEW.value_text IS NULL)
       OR (a.value_type = 'quantity' AND NEW.value_num IS NULL)
       OR (a.value_type = 'geometry' AND NEW.value_geom IS NULL)
       OR (a.value_type = 'feature' AND NEW.value_feature_id IS NULL) THEN
        RAISE EXCEPTION '% needs a % value', a.key, a.value_type;
    END IF;
    IF a.value_type = 'enum' AND NOT NEW.value_text = ANY (a.enum_values) THEN
        RAISE EXCEPTION '% is not a value of % (%)', NEW.value_text, a.key, array_to_string(a.enum_values, ', ');
    END IF;
    IF a.value_type = 'quantity' AND a.units IS NOT NULL
       AND (NEW.value_unit IS NULL OR NOT NEW.value_unit = ANY (a.units)) THEN
        RAISE EXCEPTION '% needs a unit, one of (%)', a.key, array_to_string(a.units, ', ');
    END IF;
    IF a.value_type = 'quantity' AND a.min_value IS NOT NULL AND NEW.value_num <= a.min_value THEN
        RAISE EXCEPTION '% must be more than %', a.key, a.min_value;
    END IF;
    RETURN NEW;
END $$;
