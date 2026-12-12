-- Initial schema for Gift Log.

CREATE TABLE people (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL CHECK (length(trim(name)) > 0),
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Every name a person goes by ("Nana", "Grandma Smith", ...).
-- Uniqueness is case-insensitive.
CREATE TABLE aliases (
    id        INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    alias     TEXT NOT NULL COLLATE NOCASE CHECK (length(trim(alias)) > 0),
    UNIQUE (alias)
);
CREATE INDEX aliases_person ON aliases(person_id);

-- Every person automatically gets an alias equal to their own name.
-- (If the name is already another person's alias the insert fails, which is
-- what we want: two people can't share a name.)
CREATE TRIGGER people_name_alias_ai AFTER INSERT ON people BEGIN
    INSERT INTO aliases (person_id, alias) VALUES (new.id, new.name);
END;

-- On rename, keep the old name as an alias and add the new one.
CREATE TRIGGER people_name_alias_au AFTER UPDATE OF name ON people BEGIN
    INSERT OR IGNORE INTO aliases (person_id, alias) VALUES (new.id, new.name);
END;

CREATE TABLE gifts (
    id          INTEGER PRIMARY KEY,
    year        INTEGER NOT NULL,
    event       TEXT NOT NULL CHECK (event IN ('Birthday', 'Christmas', 'Other')),
    event_note  TEXT NOT NULL DEFAULT '',
    item        TEXT NOT NULL CHECK (length(trim(item)) > 0),
    notes       TEXT NOT NULL DEFAULT '',
    photo_path  TEXT,
    entered_by  TEXT,
    entered_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    -- Idempotency key from the client so retries on a flaky network never
    -- create duplicates.
    client_id   TEXT UNIQUE
);
CREATE INDEX gifts_year_event ON gifts(year, event);
CREATE INDEX gifts_entered_at ON gifts(entered_at);

-- Who a gift came from: stores the alias used ("from Nana"); queries roll
-- up to the person via aliases.person_id.
CREATE TABLE gift_from (
    gift_id  INTEGER NOT NULL REFERENCES gifts(id) ON DELETE CASCADE,
    alias_id INTEGER NOT NULL REFERENCES aliases(id) ON DELETE RESTRICT,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (gift_id, alias_id)
);
CREATE INDEX gift_from_alias ON gift_from(alias_id);

CREATE TABLE gift_to (
    gift_id   INTEGER NOT NULL REFERENCES gifts(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE RESTRICT,
    position  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (gift_id, person_id)
);
CREATE INDEX gift_to_person ON gift_to(person_id);

-- Full-text index over item + notes (external content, synced by triggers).
CREATE VIRTUAL TABLE gifts_fts USING fts5(
    item, notes,
    content = 'gifts', content_rowid = 'id',
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TRIGGER gifts_fts_ai AFTER INSERT ON gifts BEGIN
    INSERT INTO gifts_fts (rowid, item, notes) VALUES (new.id, new.item, new.notes);
END;

CREATE TRIGGER gifts_fts_ad AFTER DELETE ON gifts BEGIN
    INSERT INTO gifts_fts (gifts_fts, rowid, item, notes)
    VALUES ('delete', old.id, old.item, old.notes);
END;

CREATE TRIGGER gifts_fts_au AFTER UPDATE OF item, notes ON gifts BEGIN
    INSERT INTO gifts_fts (gifts_fts, rowid, item, notes)
    VALUES ('delete', old.id, old.item, old.notes);
    INSERT INTO gifts_fts (rowid, item, notes) VALUES (new.id, new.item, new.notes);
END;
