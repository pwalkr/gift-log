"""Gift create/update/delete and CSV export."""

from __future__ import annotations

import csv
import io
import sqlite3

from . import activity
from . import people as people_mod
from .db import utcnow
from .search import hydrate

EVENTS = ("Birthday", "Christmas", "Other")


class EditConflict(Exception):
    """The gift changed since the client loaded it. `.current` is the latest version."""

    def __init__(self, current: dict):
        who = current.get("updated_by") or current.get("entered_by") or "Someone else"
        super().__init__(f"{who} changed this gift while you were editing it")
        self.current = current


def get_gift(conn: sqlite3.Connection, gift_id: int) -> dict:
    row = conn.execute("SELECT * FROM gifts WHERE id = ?", (gift_id,)).fetchone()
    if not row:
        raise people_mod.NotFound(f"gift {gift_id} not found")
    return hydrate(conn, [row])[0]


def _resolve_parties(conn, data: dict) -> tuple[list[int], list[int]]:
    """Alias ids for 'from' and person ids for 'to', in entry order, de-duplicated."""
    create = bool(data.get("create_missing"))
    from_ids: list[int] = []
    for aid in data.get("from_alias_ids") or []:
        if not conn.execute("SELECT 1 FROM aliases WHERE id = ?", (aid,)).fetchone():
            raise people_mod.NotFound(f"alias {aid} not found")
        from_ids.append(aid)
    for name in data.get("from_names") or []:
        from_ids.append(people_mod.resolve_name(conn, name, create)["alias_id"])

    to_ids: list[int] = []
    for pid in data.get("to_person_ids") or []:
        if not conn.execute("SELECT 1 FROM people WHERE id = ?", (pid,)).fetchone():
            raise people_mod.NotFound(f"person {pid} not found")
        to_ids.append(pid)
    for name in data.get("to_names") or []:
        to_ids.append(people_mod.resolve_name(conn, name, create)["person_id"])
    return list(dict.fromkeys(from_ids)), list(dict.fromkeys(to_ids))


def _write_parties(conn, gift_id: int, from_ids: list[int], to_ids: list[int]) -> None:
    conn.execute("DELETE FROM gift_from WHERE gift_id = ?", (gift_id,))
    conn.execute("DELETE FROM gift_to WHERE gift_id = ?", (gift_id,))
    conn.executemany(
        "INSERT INTO gift_from (gift_id, alias_id, position) VALUES (?, ?, ?)",
        [(gift_id, a, i) for i, a in enumerate(from_ids)],
    )
    conn.executemany(
        "INSERT INTO gift_to (gift_id, person_id, position) VALUES (?, ?, ?)",
        [(gift_id, p, i) for i, p in enumerate(to_ids)],
    )


def find_by_client_id(conn: sqlite3.Connection, client_id: str | None) -> int | None:
    if not client_id:
        return None
    row = conn.execute("SELECT id FROM gifts WHERE client_id = ?", (client_id,)).fetchone()
    return row[0] if row else None


def create_gift(conn: sqlite3.Connection, data: dict, entered_by: str | None) -> int:
    """Insert a gift. Caller holds a transaction."""
    from_ids, to_ids = _resolve_parties(conn, data)
    now = utcnow()
    cur = conn.execute(
        """INSERT INTO gifts (year, event, event_note, item, notes, entered_by,
                              entered_at, updated_at, client_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            data["year"],
            data["event"],
            data.get("event_note") or "",
            data["item"].strip(),
            data.get("notes") or "",
            entered_by,
            data.get("entered_at") or now,
            now,
            data.get("client_id"),
        ),
    )
    gift_id = cur.lastrowid
    _write_parties(conn, gift_id, from_ids, to_ids)
    activity.log(
        conn,
        entered_by,
        "gift",
        "add",
        gift_id=gift_id,
        data={"gift": activity.gift_snapshot(get_gift(conn, gift_id))},
    )
    return gift_id


def check_version(conn: sqlite3.Connection, gift_id: int, expected: int | None) -> None:
    """Raise NotFound, or EditConflict if `expected` is given and stale."""
    row = conn.execute("SELECT version FROM gifts WHERE id = ?", (gift_id,)).fetchone()
    if not row:
        raise people_mod.NotFound(f"gift {gift_id} not found")
    if expected is not None and row[0] != expected:
        raise EditConflict(get_gift(conn, gift_id))


def touch(conn: sqlite3.Connection, gift_id: int, user: str | None) -> None:
    """Record a change: bump version, updated_at and updated_by."""
    conn.execute(
        "UPDATE gifts SET version = version + 1, updated_at = ?, updated_by = ? WHERE id = ?",
        (utcnow(), user, gift_id),
    )


def update_gift(
    conn: sqlite3.Connection,
    gift_id: int,
    data: dict,
    user: str | None = None,
    expected_version: int | None = None,
) -> None:
    """Replace a gift's fields. Caller holds a transaction (BEGIN IMMEDIATE), so the
    version check and the write can't interleave with another edit."""
    check_version(conn, gift_id, expected_version)
    before = activity.gift_snapshot(get_gift(conn, gift_id))
    from_ids, to_ids = _resolve_parties(conn, data)
    conn.execute(
        """UPDATE gifts SET year = ?, event = ?, event_note = ?, item = ?, notes = ?,
                            updated_at = ? WHERE id = ?""",
        (
            data["year"],
            data["event"],
            data.get("event_note") or "",
            data["item"].strip(),
            data.get("notes") or "",
            utcnow(),
            gift_id,
        ),
    )
    _write_parties(conn, gift_id, from_ids, to_ids)
    touch(conn, gift_id, user)
    after = activity.gift_snapshot(get_gift(conn, gift_id))
    changes = activity.diff(before, after)
    if changes:  # saving without changing anything isn't worth a line in the log
        activity.log(
            conn,
            user,
            "gift",
            "edit",
            gift_id=gift_id,
            data={"gift": after, "changes": changes},
        )


def possible_duplicates(conn: sqlite3.Connection, gift_id: int) -> list[dict]:
    """Other gifts that look like the same present: same year and event, same item
    (ignoring case and spacing) and at least one shared recipient (or both have none)."""
    g = get_gift(conn, gift_id)
    to_ids = {t["person_id"] for t in g["to"]}
    key = " ".join(g["item"].lower().split())
    rows = conn.execute(
        """SELECT * FROM gifts WHERE id != ? AND year = ? AND event = ?
             AND lower(trim(item)) = ?""",
        (gift_id, g["year"], g["event"], key),
    ).fetchall()
    out = []
    for other in hydrate(conn, rows):
        other_to = {t["person_id"] for t in other["to"]}
        if " ".join(other["item"].lower().split()) != key:
            continue
        if (to_ids & other_to) or (not to_ids and not other_to):
            out.append(
                {
                    "id": other["id"],
                    "item": other["item"],
                    "entered_by": other["entered_by"],
                    "entered_at": other["entered_at"],
                }
            )
    return out


def delete_gift(conn: sqlite3.Connection, gift_id: int, user: str | None = None) -> str | None:
    """Delete a gift; returns its photo filename (caller removes the file)."""
    row = conn.execute("SELECT photo_path FROM gifts WHERE id = ?", (gift_id,)).fetchone()
    if not row:
        raise people_mod.NotFound(f"gift {gift_id} not found")
    snapshot = activity.gift_snapshot(get_gift(conn, gift_id))
    conn.execute("DELETE FROM gifts WHERE id = ?", (gift_id,))
    activity.log(conn, user, "gift", "delete", gift_id=gift_id, data={"gift": snapshot})
    return row[0]


def log_photo(conn: sqlite3.Connection, gift_id: int, user: str | None, added: bool) -> None:
    activity.log(
        conn,
        user,
        "gift",
        "photo_add" if added else "photo_remove",
        gift_id=gift_id,
        data={"gift": activity.gift_snapshot(get_gift(conn, gift_id))},
    )


CSV_COLUMNS = [
    "id",
    "year",
    "event",
    "event_note",
    "item",
    "from",
    "from_people",
    "to",
    "notes",
    "photo",
    "entered_by",
    "entered_at",
    "updated_at",
]


def export_csv(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT * FROM gifts ORDER BY year DESC, event, entered_at, id").fetchall()
    buf = io.StringIO()
    buf.write("﻿")  # BOM so Excel opens UTF-8 correctly; Sheets ignores it
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for g in hydrate(conn, rows):
        w.writerow(
            [
                g["id"],
                g["year"],
                g["event"],
                g["event_note"],
                g["item"],
                "; ".join(f["alias"] for f in g["from"]),
                "; ".join(dict.fromkeys(f["name"] for f in g["from"])),
                "; ".join(t["name"] for t in g["to"]),
                g["notes"],
                g["photo_path"] or "",
                g["entered_by"] or "",
                g["entered_at"],
                g["updated_at"],
            ]
        )
    return buf.getvalue()
