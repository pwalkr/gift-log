"""Gift ideas: what to give a person or group, and how far along it is.

An idea can be ordered and wrapped (independent flags). Giving it creates a
gift in the log and links the two; deleting that gift re-opens the idea.
Ideas aren't in the activity log; the gift that comes out of one is.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from . import gifts as gifts_mod
from .db import utcnow
from .people import NotFound

# Given ideas stay on the plan this long, then only the gift log has them.
GIVEN_VISIBLE_DAYS = 90

_SELECT = """SELECT i.id, i.person_id, i.item, i.ordered, i.wrapped, i.gift_id, i.given_at,
                    i.created_by, i.created_at,
                    g.year AS gift_year, g.event AS gift_event, g.event_note AS gift_event_note
               FROM ideas i LEFT JOIN gifts g ON g.id = i.gift_id"""


def _idea(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["ordered"], d["wrapped"] = bool(d["ordered"]), bool(d["wrapped"])
    year, event, note = d.pop("gift_year"), d.pop("gift_event"), d.pop("gift_event_note")
    d["gift"] = {"year": year, "event": event, "event_note": note} if d["gift_id"] else None
    return d


def get_idea(conn: sqlite3.Connection, idea_id: int) -> dict:
    row = conn.execute(f"{_SELECT} WHERE i.id = ?", (idea_id,)).fetchone()
    if not row:
        raise NotFound(f"idea {idea_id} not found")
    return _idea(row)


def list_plan(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict]:
    """People and groups with ideas (by name), each with their ideas, oldest first.

    Includes open ideas and those given in the last GIVEN_VISIBLE_DAYS.
    """
    cutoff = (now or datetime.now(UTC)) - timedelta(days=GIVEN_VISIBLE_DAYS)
    ideas: dict[int, list[dict]] = {}
    for r in conn.execute(
        f"{_SELECT} WHERE i.gift_id IS NULL OR i.given_at >= ? ORDER BY i.id",
        (cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),),
    ):
        ideas.setdefault(r["person_id"], []).append(_idea(r))
    return [
        {**dict(p), "ideas": ideas[p["id"]]}
        for p in conn.execute("SELECT id, name, kind FROM people ORDER BY name COLLATE NOCASE")
        if p["id"] in ideas
    ]


def find_by_client_id(conn: sqlite3.Connection, client_id: str | None) -> int | None:
    if not client_id:
        return None
    row = conn.execute("SELECT id FROM ideas WHERE client_id = ?", (client_id,)).fetchone()
    return row[0] if row else None


# Callers wrap the functions below in db.transaction().


def create_idea(conn: sqlite3.Connection, data: dict, user: str | None) -> int:
    person_id = data["person_id"]
    if not conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone():
        raise NotFound(f"person {person_id} not found")
    return conn.execute(
        """INSERT INTO ideas (person_id, item, ordered, wrapped, created_by, created_at, client_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            person_id,
            data["item"].strip(),
            bool(data.get("ordered")),
            bool(data.get("wrapped")),
            user,
            utcnow(),
            data.get("client_id"),
        ),
    ).lastrowid


def update_idea(
    conn: sqlite3.Connection,
    idea_id: int,
    item: str | None = None,
    ordered: bool | None = None,
    wrapped: bool | None = None,
) -> None:
    """Change only the fields given, so two people ticking different boxes don't clash."""
    get_idea(conn, idea_id)
    if item is not None:
        conn.execute("UPDATE ideas SET item = ? WHERE id = ?", (item.strip(), idea_id))
    if ordered is not None:
        conn.execute("UPDATE ideas SET ordered = ? WHERE id = ?", (ordered, idea_id))
    if wrapped is not None:
        conn.execute("UPDATE ideas SET wrapped = ? WHERE id = ?", (wrapped, idea_id))


def delete_idea(conn: sqlite3.Connection, idea_id: int) -> None:
    get_idea(conn, idea_id)
    conn.execute("DELETE FROM ideas WHERE id = ?", (idea_id,))


def clear_person(conn: sqlite3.Connection, person_id: int, through_id: int) -> int:
    """Take someone off the plan: delete their ideas, returning how many.

    Only ideas up to `through_id` (the newest the user saw) go, so one added by
    someone else in the meantime isn't lost unseen. Gifts in the log stay.
    """
    return conn.execute(
        "DELETE FROM ideas WHERE person_id = ? AND id <= ?", (person_id, through_id)
    ).rowcount


def give(conn: sqlite3.Connection, idea_id: int, occasion: dict, user: str | None) -> int:
    """Add the idea to the gift log (to its person) and link it. Returns the gift id.

    Safe to repeat: an idea that was already given returns the same gift.
    """
    idea = get_idea(conn, idea_id)
    if idea["gift_id"]:
        return idea["gift_id"]
    gift_id = gifts_mod.create_gift(
        conn,
        {
            "year": occasion["year"],
            "event": occasion["event"],
            "event_note": occasion.get("event_note") or "",
            "item": idea["item"],
            "to_person_ids": [idea["person_id"]],
        },
        user,
    )
    conn.execute(
        "UPDATE ideas SET gift_id = ?, given_at = ? WHERE id = ?", (gift_id, utcnow(), idea_id)
    )
    return gift_id
