-- migrate:up

DROP TRIGGER line_label ON store.claim;
CREATE TRIGGER line_label AFTER INSERT ON store.claim
    FOR EACH ROW WHEN (NEW.attribute_key = 'name' AND NEW.status = 'accepted')
    EXECUTE FUNCTION store.line_label();
CREATE TRIGGER line_label_decided AFTER UPDATE OF status ON store.claim
    FOR EACH ROW WHEN (NEW.attribute_key = 'name' AND (OLD.status = 'accepted' OR NEW.status = 'accepted'))
    EXECUTE FUNCTION store.line_label();

SELECT set_config('lineage.agent_id', '00000000-0000-0000-0000-000000000001', true);
UPDATE store.feature f SET label = n.value_text
FROM (SELECT DISTINCT ON (c.feature_id) c.feature_id, c.value_text
      FROM store.claim c
      WHERE c.attribute_key = 'name' AND c.status = 'accepted'
      ORDER BY c.feature_id, coalesce(c.start_latest, c.start_earliest) DESC NULLS LAST, c.created_at DESC) n
WHERE f.id = n.feature_id AND f.kind = 'line' AND f.label IS DISTINCT FROM n.value_text;

-- migrate:down

DROP TRIGGER line_label_decided ON store.claim;
DROP TRIGGER line_label ON store.claim;
CREATE TRIGGER line_label AFTER INSERT OR UPDATE OF status ON store.claim
    FOR EACH ROW WHEN (NEW.attribute_key = 'name') EXECUTE FUNCTION store.line_label();
