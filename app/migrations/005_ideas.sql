-- Gift planning: ideas for a person or group, before they become gifts.
--
-- "Given" is not a flag: an idea is given when it has a gift in the log
-- (gift_id). Deleting that gift clears the link, so the idea is open again.

CREATE TABLE ideas (
    id         INTEGER PRIMARY KEY,
    -- RESTRICT: deleting a person must not silently drop their ideas.
    person_id  INTEGER NOT NULL REFERENCES people(id) ON DELETE RESTRICT,
    item       TEXT NOT NULL CHECK (length(trim(item)) > 0),
    ordered    INTEGER NOT NULL DEFAULT 0 CHECK (ordered IN (0, 1)),
    wrapped    INTEGER NOT NULL DEFAULT 0 CHECK (wrapped IN (0, 1)),
    gift_id    INTEGER REFERENCES gifts(id) ON DELETE SET NULL,
    given_at   TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL,
    -- Idempotency key, as on gifts: a retried POST doesn't add it twice.
    client_id  TEXT UNIQUE
);
CREATE INDEX ideas_person ON ideas(person_id);
CREATE INDEX ideas_gift ON ideas(gift_id);
