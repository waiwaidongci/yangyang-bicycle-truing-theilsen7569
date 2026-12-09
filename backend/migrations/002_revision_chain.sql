-- Revision chain: a corrected (re-measured) plan is appended to the original
-- plan's chain instead of replacing it, so the original approval and the
-- corrected plan stay readable side by side.

ALTER TABLE runs ADD COLUMN supersedes_run_id uuid REFERENCES runs(id);
ALTER TABLE runs ADD COLUMN root_run_id uuid REFERENCES runs(id);
ALTER TABLE runs ADD COLUMN revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1);

UPDATE runs SET root_run_id = id WHERE root_run_id IS NULL;
ALTER TABLE runs ALTER COLUMN root_run_id SET NOT NULL;

ALTER TABLE runs ADD CONSTRAINT runs_revision_matches_root
    CHECK ((revision = 1) = (supersedes_run_id IS NULL));

CREATE UNIQUE INDEX runs_one_successor ON runs (supersedes_run_id)
    WHERE supersedes_run_id IS NOT NULL;
CREATE INDEX runs_revision_chain ON runs (root_run_id, revision);
