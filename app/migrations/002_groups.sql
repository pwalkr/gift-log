-- Groups: a "person" row can be a group ("The Smiths", "Nana & Grandpa").
-- Gifts given by or to a group store the group itself, not its members.

ALTER TABLE people ADD COLUMN kind TEXT NOT NULL DEFAULT 'person'
    CHECK (kind IN ('person', 'group'));

-- Optional membership list; a group may have no members.
-- Groups can't contain groups.
CREATE TABLE group_members (
    group_id  INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (group_id, person_id),
    CHECK (group_id != person_id)
);
CREATE INDEX group_members_person ON group_members(person_id);

CREATE TRIGGER group_members_kinds BEFORE INSERT ON group_members
WHEN (SELECT kind FROM people WHERE id = new.group_id) IS NOT 'group'
  OR (SELECT kind FROM people WHERE id = new.person_id) IS NOT 'person'
BEGIN
    SELECT RAISE(ABORT, 'group_members links a group to a person');
END;

-- Converting kinds must not leave memberships pointing the wrong way.
CREATE TRIGGER people_kind_to_person BEFORE UPDATE OF kind ON people
WHEN new.kind = 'person' AND old.kind = 'group'
 AND EXISTS (SELECT 1 FROM group_members WHERE group_id = new.id)
BEGIN
    SELECT RAISE(ABORT, 'remove the group''s members before converting it to a person');
END;

CREATE TRIGGER people_kind_to_group BEFORE UPDATE OF kind ON people
WHEN new.kind = 'group' AND old.kind = 'person'
 AND EXISTS (SELECT 1 FROM group_members WHERE person_id = new.id)
BEGIN
    SELECT RAISE(ABORT, 'remove the person from their groups before converting them to a group');
END;
