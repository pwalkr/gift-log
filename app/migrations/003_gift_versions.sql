-- Optimistic concurrency for edits: every change to a gift bumps `version`.
-- A client that sends the version it loaded gets a 409 if someone else saved
-- in between, instead of silently overwriting their change.

ALTER TABLE gifts ADD COLUMN version INTEGER NOT NULL DEFAULT 1;

-- Who made the latest change (from the proxy's user header), for the
-- "changed by …" message. entered_by still records who created the gift.
ALTER TABLE gifts ADD COLUMN updated_by TEXT;
