-- migrate:up

-- When a source was added to a claim, and by whom. A claim's own citations come in the
-- same transaction as the claim, so they share its time; a later one is a source a person
-- added to a claim already in store (a bundle's `claim_citations`), and history shows it.
-- Rows from before this migration have neither: their time is not known.
ALTER TABLE store.claim_citation ADD COLUMN added_at timestamptz;
ALTER TABLE store.claim_citation ADD COLUMN added_by uuid REFERENCES store.agent;
ALTER TABLE store.claim_citation ALTER COLUMN added_at SET DEFAULT now();
ALTER TABLE store.claim_citation ALTER COLUMN added_by SET DEFAULT store.current_agent();

-- History reads claims and reviews by time.
CREATE INDEX claim_created ON store.claim (created_at);
CREATE INDEX review_created ON store.review (created_at);

-- migrate:down

DROP INDEX store.review_created;
DROP INDEX store.claim_created;
ALTER TABLE store.claim_citation DROP COLUMN added_by;
ALTER TABLE store.claim_citation DROP COLUMN added_at;
