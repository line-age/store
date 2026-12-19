-- migrate:up

-- One more thing the registry says of an attribute (lineage_model.attributes keeps the same,
-- and a test checks the two agree):
--
-- - `fixed_for_life`: a section has one value for its whole life. A pipe relaid at a new
--   diameter is a new section (docs/scenarios.md, "Which table an attribute goes in"), so
--   two different diameters on one section disagree whatever their dates.
--
-- Store's write rules do not change.
ALTER TABLE store.attribute
    ADD COLUMN fixed_for_life boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT attribute_fixed_is_one CHECK (NOT (fixed_for_life AND cardinality = 'many'));

-- Written as store's own agent, like the seed: every write names one.
SELECT set_config('lineage.agent_id', '00000000-0000-0000-0000-000000000001', true);
UPDATE store.attribute SET fixed_for_life = true WHERE key = 'diameter';

CREATE FUNCTION store.base_unit(attribute text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE attribute WHEN 'diameter' THEN 'in' END
$$;

-- A quantity in its attribute's base unit, to a thousandth, so 254 mm and 10 in are one
-- size. NULL when the attribute is not converted, or the unit is not one it converts.
CREATE FUNCTION store.value_norm(attribute text, value numeric, unit text) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN attribute = 'diameter' AND unit = 'in' THEN round(value, 3)
                WHEN attribute = 'diameter' AND unit = 'mm' THEN round(value / 25.4, 3) END
$$;

-- migrate:down

DROP FUNCTION store.value_norm, store.base_unit;
ALTER TABLE store.attribute DROP CONSTRAINT attribute_fixed_is_one, DROP COLUMN fixed_for_life;
