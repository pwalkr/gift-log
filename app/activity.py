"""Activity log: who added, edited or removed what, and when.

Gift changes are recorded inside gifts.py (so the API, scripts and the importer
all show up); people changes are recorded by the routes in main.py. Every row
carries a JSON snapshot, so removed gifts can still be described.
"""

from __future__ import annotations

import json
import sqlite3

from .db import utcnow

# Fields compared for "edit" entries, in display order.
GIFT_FIELDS = ("item", "year", "event", "event_note", "notes", "from", "to")


def gift_snapshot(g: dict) -> dict:
    """The parts of a hydrated gift worth remembering."""
    return {
        "item": g["item"],
        "year": g["year"],
        "event": g["event"],
        "event_note": g["event_note"],
        "notes": g["notes"],
        "from": [f["alias"] for f in g["from"]],
        "to": [t["name"] for t in g["to"]],
    }


def person_snapshot(p: dict) -> dict:
    return {"name": p["name"], "kind": p.get("kind", "person")}


def diff(before: dict, after: dict) -> list[dict]:
    """Field-level changes between two gift snapshots.

    Lists (from/to) report what was added and removed; other fields old → new.
    """
    out = []
    for field in GIFT_FIELDS:
        old, new = before.get(field), after.get(field)
        if old == new:
            continue
        if isinstance(old, list) or isinstance(new, list):
            old, new = old or [], new or []
            out.append(
                {
                    "field": field,
                    "added": [x for x in new if x not in old],
                    "removed": [x for x in old if x not in new],
                }
            )
        else:
            out.append({"field": field, "from": old, "to": new})
    return out


def log(
    conn: sqlite3.Connection,
    user: str | None,
    entity: str,
    action: str,
    *,
    gift_id: int | None = None,
    person_id: int | None = None,
    data: dict | None = None,
) -> None:
    """Record one change. Call inside the same transaction as the change."""
    conn.execute(
        """INSERT INTO activity (at, user, entity, action, gift_id, person_id, data)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            utcnow(),
            user,
            entity,
            action,
            gift_id,
            person_id,
            json.dumps(data or {}, ensure_ascii=False),
        ),
    )


def recent(conn: sqlite3.Connection, limit: int = 50, before: int | None = None) -> dict:
    """Newest first. Page with `before` = the last id you got (`next_before`).

    Each entry says whether its gift/person still exists, so the client knows
    whether it can be opened.
    """
    rows = conn.execute(
        """SELECT * FROM activity WHERE (:before IS NULL OR id < :before)
            ORDER BY id DESC LIMIT :n""",
        {"before": before, "n": limit + 1},
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    gift_ids = {r["gift_id"] for r in rows if r["gift_id"] is not None}
    person_ids = {r["person_id"] for r in rows if r["person_id"] is not None}

    def existing(table: str, ids: set[int]) -> set[int]:
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        return {
            r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE id IN ({marks})", list(ids))
        }

    live_gifts = existing("gifts", gift_ids)
    live_people = existing("people", person_ids)
    items = []
    for r in rows:
        d = dict(r)
        d["data"] = json.loads(d["data"] or "{}")
        d["exists"] = (
            d["gift_id"] in live_gifts if d["entity"] == "gift" else d["person_id"] in live_people
        )
        items.append(d)
    return {"items": items, "more": more, "next_before": items[-1]["id"] if more else None}
