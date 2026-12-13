-- Activity log: one row per change to a gift or person, newest = highest id.
--
-- `data` is a JSON snapshot taken at the time of the change, so an entry can
-- still be described after the gift or person is gone:
--   gift rows:   {"gift": {item, year, event, event_note, notes, from[], to[]},
--                 "changes": [...]}   (edits only)
--   person rows: {"person": {name, kind}, ...action-specific fields}
-- gift_id / person_id are deliberately not foreign keys: rows outlive what
-- they describe.

CREATE TABLE activity (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    user      TEXT,
    entity    TEXT NOT NULL CHECK (entity IN ('gift', 'person')),
    action    TEXT NOT NULL,
    gift_id   INTEGER,
    person_id INTEGER,
    data      TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX activity_gift ON activity(gift_id);
CREATE INDEX activity_person ON activity(person_id);

-- Backfill what can be reconstructed: an "add" for every existing gift, and
-- an "edit" (without details) for gifts changed since versioning (003).
-- Removals made before this migration weren't recorded anywhere.
WITH snap AS (
    SELECT g.id, g.entered_at, g.entered_by, g.updated_at, g.updated_by, g.version,
           json_object(
               'item', g.item, 'year', g.year, 'event', g.event,
               'event_note', g.event_note, 'notes', g.notes,
               -- json(...): a subquery's result is plain text to json_object,
               -- which would store the array as a string.
               'from', json((SELECT json_group_array(alias) FROM (
                            SELECT a.alias FROM gift_from gf
                              JOIN aliases a ON a.id = gf.alias_id
                             WHERE gf.gift_id = g.id ORDER BY gf.position))),
               'to', json((SELECT json_group_array(name) FROM (
                            SELECT p.name FROM gift_to gt
                              JOIN people p ON p.id = gt.person_id
                             WHERE gt.gift_id = g.id ORDER BY gt.position)))
           ) AS gift
      FROM gifts g
)
INSERT INTO activity (at, user, entity, action, gift_id, data)
SELECT at, user, 'gift', action, id, data FROM (
    SELECT entered_at AS at, entered_by AS user, 'add' AS action, id, 0 AS ord,
           json_object('gift', json(gift), 'backfilled', json('true')) AS data
      FROM snap
    UNION ALL
    SELECT updated_at, updated_by, 'edit', id, 1,
           json_object('gift', json(gift), 'changes', json('[]'), 'backfilled', json('true'))
      FROM snap WHERE version > 1
)
ORDER BY at, id, ord;
