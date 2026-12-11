-- migrate:up

-- Two more things the registry says of an attribute (lineage_model.attributes keeps the same,
-- and a test checks the two agree):
--
-- - `fixed_for_life`: a section has one value for its whole life. A pipe relaid at a new
--   diameter is a new section (docs/scenarios.md, "Which table an attribute goes in"), so
--   two different diameters on one section disagree whatever their dates.
-- - `base_unit` and `unit_factors`: for a quantity, the unit values are compared and sorted
--   in, and how many of each allowed unit make one base unit. 254 mm is 10 in.
--
-- Store's write rules do not change.
ALTER TABLE store.attribute
    ADD COLUMN fixed_for_life boolean NOT NULL DEFAULT false,
    ADD COLUMN base_unit      text,    -- quantity only; NULL: values are not converted
    ADD COLUMN unit_factors   jsonb;   -- {"unit": how many of it make one base unit}

-- Written as store's own agent, like the seed: every write names one.
SELECT set_config('lineage.agent_id', '00000000-0000-0000-0000-000000000001', true);
UPDATE store.attribute SET fixed_for_life = true, base_unit = 'in', unit_factors = '{"in": 1, "mm": 25.4}'
WHERE key = 'diameter';

-- A quantity in its attribute's base unit, to a thousandth, so 254 mm and 10 in are one
-- size. NULL when the attribute is not converted, or the unit is not one it converts (a
-- value written before units existed has none).
CREATE FUNCTION store.value_norm(attribute text, value numeric, unit text) RETURNS numeric
LANGUAGE sql STABLE AS $$
    SELECT round(value / (a.unit_factors ->> unit)::numeric, 3)
    FROM store.attribute a WHERE a.key = attribute AND a.unit_factors ? unit
$$;

-- migrate:down

DROP FUNCTION store.value_norm;
ALTER TABLE store.attribute DROP COLUMN fixed_for_life, DROP COLUMN base_unit, DROP COLUMN unit_factors;
