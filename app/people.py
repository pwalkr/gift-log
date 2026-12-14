"""People, groups and aliases: lookup, typeahead, and management.

A row in `people` is either a person or a group (`kind`). Groups have aliases
like people and can be on gifts; `group_members` optionally lists who is in a
group. Groups never contain groups.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from .db import like_escape

KINDS = ("person", "group")

# People list ranking: each gift someone gave or received counts 1, halving for
# every HALF_LIFE_YEARS of age. A few gifts this year beat many from long ago.
HALF_LIFE_YEARS = 2.0


class Conflict(Exception):
    """A name/alias is already taken. `.person` holds the existing owner."""

    def __init__(self, message: str, person: dict | None = None):
        super().__init__(message)
        self.person = person


class NotFound(Exception):
    pass


def clean_name(s: str) -> str:
    return " ".join((s or "").split())


# ---------------------------------------------------------------- lookups


def get_person(conn: sqlite3.Connection, person_id: int) -> dict:
    row = conn.execute(
        "SELECT id, name, notes, kind FROM people WHERE id = ?", (person_id,)
    ).fetchone()
    if not row:
        raise NotFound(f"person {person_id} not found")
    p = dict(row)
    p["aliases"] = [
        {
            "id": a["id"],
            "alias": a["alias"],
            "is_name": a["alias"].lower() == p["name"].lower(),
            "uses": a["uses"],
        }
        for a in conn.execute(
            """SELECT a.id, a.alias,
                      (SELECT count(*) FROM gift_from gf WHERE gf.alias_id = a.id) AS uses
                 FROM aliases a WHERE a.person_id = ? ORDER BY a.alias""",
            (person_id,),
        )
    ]
    p["gifts_from"] = conn.execute(
        """SELECT count(DISTINCT gf.gift_id) FROM gift_from gf
             JOIN aliases a ON a.id = gf.alias_id WHERE a.person_id = ?""",
        (person_id,),
    ).fetchone()[0]
    p["gifts_to"] = conn.execute(
        "SELECT count(*) FROM gift_to WHERE person_id = ?", (person_id,)
    ).fetchone()[0]
    p["members"] = [
        dict(r)
        for r in conn.execute(
            """SELECT p.id, p.name FROM group_members gm JOIN people p ON p.id = gm.person_id
                WHERE gm.group_id = ? ORDER BY p.name COLLATE NOCASE""",
            (person_id,),
        )
    ]
    p["groups"] = [
        dict(r)
        for r in conn.execute(
            """SELECT p.id, p.name FROM group_members gm JOIN people p ON p.id = gm.group_id
                WHERE gm.person_id = ? ORDER BY p.name COLLATE NOCASE""",
            (person_id,),
        )
    ]
    return p


def activity(conn: sqlite3.Connection, this_year: int | None = None) -> dict[int, dict]:
    """person_id -> {"score", "last_year"} from gifts they gave (any alias) or got."""
    this_year = this_year or date.today().year
    out: dict[int, dict] = {}
    for pid, year, n in conn.execute(
        """WITH involved AS (
               SELECT gt.person_id AS pid, g.year FROM gift_to gt
                 JOIN gifts g ON g.id = gt.gift_id
               UNION ALL
               SELECT a.person_id, g.year FROM gift_from gf
                 JOIN aliases a ON a.id = gf.alias_id
                 JOIN gifts g ON g.id = gf.gift_id)
           SELECT pid, year, count(*) FROM involved GROUP BY pid, year"""
    ):
        a = out.setdefault(pid, {"score": 0.0, "last_year": year})
        a["score"] += n * 0.5 ** (max(0, this_year - year) / HALF_LIFE_YEARS)
        a["last_year"] = max(a["last_year"], year)
    return out


def list_people(conn: sqlite3.Connection, this_year: int | None = None) -> list[dict]:
    """Everyone, most frequent/recent first (see HALF_LIFE_YEARS), then by name."""
    people = {
        r["id"]: {**dict(r), "aliases": [], "members": [], "groups": []}
        for r in conn.execute(
            """SELECT p.id, p.name, p.notes, p.kind,
                      (SELECT count(DISTINCT gf.gift_id) FROM gift_from gf
                         JOIN aliases a ON a.id = gf.alias_id
                        WHERE a.person_id = p.id) AS gifts_from,
                      (SELECT count(*) FROM gift_to gt WHERE gt.person_id = p.id) AS gifts_to
                 FROM people p ORDER BY p.name COLLATE NOCASE"""
        )
    }
    for a in conn.execute("SELECT id, person_id, alias FROM aliases ORDER BY alias"):
        p = people.get(a["person_id"])
        if p is not None and a["alias"].lower() != p["name"].lower():
            p["aliases"].append({"id": a["id"], "alias": a["alias"]})
    for m in conn.execute("SELECT group_id, person_id FROM group_members"):
        g, p = people.get(m["group_id"]), people.get(m["person_id"])
        if g and p:
            g["members"].append({"id": p["id"], "name": p["name"]})
            p["groups"].append({"id": g["id"], "name": g["name"]})
    act = activity(conn, this_year)
    for p in people.values():
        p["members"].sort(key=lambda x: x["name"].lower())
        p["groups"].sort(key=lambda x: x["name"].lower())
        a = act.get(p["id"], {})
        p["score"] = round(a.get("score", 0.0), 4)
        p["last_year"] = a.get("last_year")
    return sorted(
        people.values(),
        key=lambda p: (-p["score"], -(p["last_year"] or 0), p["name"].lower()),
    )


def find_alias(conn: sqlite3.Connection, text: str) -> sqlite3.Row | None:
    """Exact, case-insensitive alias lookup."""
    return conn.execute(
        """SELECT a.id AS alias_id, a.alias, p.id AS person_id, p.name, p.kind
             FROM aliases a JOIN people p ON p.id = a.person_id
            WHERE a.alias = ?""",
        (clean_name(text),),
    ).fetchone()


def suggest(conn: sqlite3.Connection, q: str, limit: int = 8) -> list[dict]:
    """Typeahead over aliases: exact, then prefix, then word-prefix, then substring.

    Within a rank, more-used aliases come first.
    """
    q = clean_name(q)
    if not q:
        return []
    e = like_escape(q)
    rows = conn.execute(
        r"""SELECT a.id AS alias_id, a.alias, p.id AS person_id, p.name, p.kind,
                   CASE WHEN a.alias = :q THEN 0
                        WHEN a.alias LIKE :prefix ESCAPE '\' THEN 1
                        WHEN a.alias LIKE :word ESCAPE '\' THEN 2
                        ELSE 3 END AS rank,
                   (SELECT count(*) FROM gift_from gf WHERE gf.alias_id = a.id)
                 + (SELECT count(*) FROM gift_to gt WHERE gt.person_id = p.id) AS uses
              FROM aliases a JOIN people p ON p.id = a.person_id
             WHERE a.alias LIKE :sub ESCAPE '\'
             ORDER BY rank, uses DESC, a.alias COLLATE NOCASE
             LIMIT :limit""",
        {"q": q, "prefix": e + "%", "word": "% " + e + "%", "sub": "%" + e + "%", "limit": limit},
    ).fetchall()
    return [
        {
            "alias_id": r["alias_id"],
            "alias": r["alias"],
            "person_id": r["person_id"],
            "name": r["name"],
            "kind": r["kind"],
            "exact": r["rank"] == 0,
        }
        for r in rows
    ]


def recent(conn: sqlite3.Connection, side: str, limit: int = 8) -> list[dict]:
    """Recently used aliases (side='from') or people (side='to')."""
    if side == "from":
        sql = """SELECT a.id AS alias_id, a.alias, p.id AS person_id, p.name, p.kind,
                        max(g.entered_at) AS last
                   FROM gift_from gf
                   JOIN gifts g ON g.id = gf.gift_id
                   JOIN aliases a ON a.id = gf.alias_id
                   JOIN people p ON p.id = a.person_id
                  GROUP BY a.id ORDER BY last DESC LIMIT ?"""
    else:
        sql = """SELECT na.id AS alias_id, p.name AS alias, p.id AS person_id, p.name, p.kind,
                        max(g.entered_at) AS last
                   FROM gift_to gt
                   JOIN gifts g ON g.id = gt.gift_id
                   JOIN people p ON p.id = gt.person_id
                   LEFT JOIN aliases na ON na.person_id = p.id AND na.alias = p.name
                  GROUP BY p.id ORDER BY last DESC LIMIT ?"""
    return [
        {
            "alias_id": r["alias_id"],
            "alias": r["alias"],
            "person_id": r["person_id"],
            "name": r["name"],
            "kind": r["kind"],
        }
        for r in conn.execute(sql, (limit,))
    ]


def match_people(conn: sqlite3.Connection, text: str) -> list[int]:
    """Person ids whose aliases match `text` (used by search).

    An exact alias match wins; otherwise any alias that starts with `text` or
    has a word starting with it ("bee" -> "Aunt Bee").
    """
    text = clean_name(text)
    if not text:
        return []
    exact = conn.execute(
        "SELECT DISTINCT person_id FROM aliases WHERE alias = ?", (text,)
    ).fetchall()
    if exact:
        return [r[0] for r in exact]
    e = like_escape(text)
    rows = conn.execute(
        r"""SELECT DISTINCT person_id FROM aliases
             WHERE alias LIKE ? ESCAPE '\' OR alias LIKE ? ESCAPE '\'""",
        (e + "%", "% " + e + "%"),
    ).fetchall()
    return [r[0] for r in rows]


def kinds_of(conn: sqlite3.Connection, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return dict(conn.execute(f"SELECT id, kind FROM people WHERE id IN ({marks})", ids).fetchall())


def groups_of(conn: sqlite3.Connection, person_ids: list[int]) -> dict[int, list[int]]:
    """group_id -> the given people who are members of it."""
    if not person_ids:
        return {}
    marks = ",".join("?" * len(person_ids))
    out: dict[int, list[int]] = {}
    for g, p in conn.execute(
        f"SELECT group_id, person_id FROM group_members WHERE person_id IN ({marks})",
        person_ids,
    ):
        out.setdefault(g, []).append(p)
    return out


def members_of(conn: sqlite3.Connection, group_ids: list[int]) -> list[int]:
    if not group_ids:
        return []
    marks = ",".join("?" * len(group_ids))
    return [
        r[0]
        for r in conn.execute(
            f"SELECT DISTINCT person_id FROM group_members WHERE group_id IN ({marks})",
            group_ids,
        )
    ]


# ------------------------------------------------------------- mutations
# Callers wrap these in db.transaction().


def _alias_owner(conn: sqlite3.Connection, alias: str) -> dict | None:
    row = find_alias(conn, alias)
    if not row:
        return None
    return {
        "id": row["person_id"],
        "name": row["name"],
        "alias": row["alias"],
        "alias_id": row["alias_id"],
        "kind": row["kind"],
    }


def create_person(
    conn: sqlite3.Connection,
    name: str,
    notes: str = "",
    kind: str = "person",
    member_ids: list[int] | None = None,
) -> int:
    name = clean_name(name)
    if not name:
        raise ValueError("name is required")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if member_ids and kind != "group":
        raise ValueError("only groups have members")
    owner = _alias_owner(conn, name)
    if owner:
        raise Conflict(f"'{owner['alias']}' already belongs to {owner['name']}", owner)
    cur = conn.execute(
        "INSERT INTO people (name, notes, kind) VALUES (?, ?, ?)", (name, notes or "", kind)
    )
    for pid in member_ids or []:
        add_member(conn, cur.lastrowid, pid)
    return cur.lastrowid


def _kind(conn: sqlite3.Connection, person_id: int) -> str:
    row = conn.execute("SELECT kind FROM people WHERE id = ?", (person_id,)).fetchone()
    if not row:
        raise NotFound(f"person {person_id} not found")
    return row[0]


def add_member(conn: sqlite3.Connection, group_id: int, person_id: int) -> None:
    if _kind(conn, group_id) != "group":
        raise ValueError("Only groups have members")
    if _kind(conn, person_id) != "person":
        raise ValueError("Groups can't contain other groups")
    conn.execute(
        "INSERT OR IGNORE INTO group_members (group_id, person_id) VALUES (?, ?)",
        (group_id, person_id),
    )


def remove_member(conn: sqlite3.Connection, group_id: int, person_id: int) -> None:
    _kind(conn, group_id)
    conn.execute(
        "DELETE FROM group_members WHERE group_id = ? AND person_id = ?", (group_id, person_id)
    )


def set_kind(conn: sqlite3.Connection, person_id: int, kind: str) -> None:
    """Convert a person to a group or back.

    person -> group: they are removed from any groups they belonged to.
    group -> person: the member list is cleared.
    Gifts stay exactly as they are.
    """
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    current = _kind(conn, person_id)
    if current == kind:
        return
    if kind == "group":
        conn.execute("DELETE FROM group_members WHERE person_id = ?", (person_id,))
    else:
        conn.execute("DELETE FROM group_members WHERE group_id = ?", (person_id,))
    conn.execute("UPDATE people SET kind = ? WHERE id = ?", (kind, person_id))


def update_person(
    conn: sqlite3.Connection,
    person_id: int,
    name: str | None = None,
    notes: str | None = None,
    kind: str | None = None,
) -> None:
    current = conn.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()
    if not current:
        raise NotFound(f"person {person_id} not found")
    if name is not None:
        name = clean_name(name)
        if not name:
            raise ValueError("name is required")
        owner = _alias_owner(conn, name)
        if owner and owner["id"] != person_id:
            raise Conflict(f"'{owner['alias']}' already belongs to {owner['name']}", owner)
        if owner and owner["alias"] != name:
            # Same person, different capitalisation: fix the alias text too.
            conn.execute("UPDATE aliases SET alias = ? WHERE id = ?", (name, owner["alias_id"]))
        conn.execute("UPDATE people SET name = ? WHERE id = ?", (name, person_id))
    if notes is not None:
        conn.execute("UPDATE people SET notes = ? WHERE id = ?", (notes, person_id))
    if kind is not None:
        set_kind(conn, person_id, kind)


def add_alias(conn: sqlite3.Connection, person_id: int, alias: str) -> int:
    alias = clean_name(alias)
    if not alias:
        raise ValueError("alias is required")
    if not conn.execute("SELECT 1 FROM people WHERE id = ?", (person_id,)).fetchone():
        raise NotFound(f"person {person_id} not found")
    owner = _alias_owner(conn, alias)
    if owner:
        if owner["id"] == person_id:
            return owner["alias_id"]
        raise Conflict(f"'{owner['alias']}' already belongs to {owner['name']}", owner)
    cur = conn.execute("INSERT INTO aliases (person_id, alias) VALUES (?, ?)", (person_id, alias))
    return cur.lastrowid


def name_alias_id(conn: sqlite3.Connection, person_id: int) -> int:
    row = conn.execute(
        """SELECT a.id FROM aliases a JOIN people p ON p.id = a.person_id
            WHERE p.id = ? AND a.alias = p.name""",
        (person_id,),
    ).fetchone()
    if row:
        return row[0]
    name = conn.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()
    if not name:
        raise NotFound(f"person {person_id} not found")
    return conn.execute(
        "INSERT INTO aliases (person_id, alias) VALUES (?, ?)", (person_id, name[0])
    ).lastrowid


def delete_alias(conn: sqlite3.Connection, alias_id: int) -> None:
    """Remove an alias. Gifts recorded under it are moved to the person's name."""
    row = conn.execute(
        """SELECT a.id, a.alias, a.person_id, p.name FROM aliases a
             JOIN people p ON p.id = a.person_id WHERE a.id = ?""",
        (alias_id,),
    ).fetchone()
    if not row:
        raise NotFound(f"alias {alias_id} not found")
    if row["alias"].lower() == row["name"].lower():
        raise ValueError("Can't remove a person's own name; rename them instead")
    target = name_alias_id(conn, row["person_id"])
    conn.execute(
        """INSERT OR IGNORE INTO gift_from (gift_id, alias_id, position)
           SELECT gift_id, ?, position FROM gift_from WHERE alias_id = ?""",
        (target, alias_id),
    )
    conn.execute("DELETE FROM gift_from WHERE alias_id = ?", (alias_id,))
    conn.execute("DELETE FROM aliases WHERE id = ?", (alias_id,))


def merge_people(conn: sqlite3.Connection, target_id: int, source_id: int) -> None:
    """Fold `source` into `target`: all aliases and gifts move; source is deleted."""
    if target_id == source_id:
        raise ValueError("Can't merge a person into themselves")
    src = conn.execute(
        "SELECT id, name, notes, kind FROM people WHERE id = ?", (source_id,)
    ).fetchone()
    tgt = conn.execute(
        "SELECT id, name, notes, kind FROM people WHERE id = ?", (target_id,)
    ).fetchone()
    if not src or not tgt:
        raise NotFound("person not found")
    if src["kind"] != tgt["kind"]:
        raise ValueError(
            f"Can't merge a {src['kind']} into a {tgt['kind']}; convert {src['name']} first"
        )
    conn.execute("UPDATE aliases SET person_id = ? WHERE person_id = ?", (target_id, source_id))
    # Memberships move too: a person's groups, or a group's members.
    conn.execute(
        """INSERT OR IGNORE INTO group_members (group_id, person_id)
           SELECT group_id, ? FROM group_members WHERE person_id = ?""",
        (target_id, source_id),
    )
    conn.execute("DELETE FROM group_members WHERE person_id = ?", (source_id,))
    conn.execute(
        """INSERT OR IGNORE INTO group_members (group_id, person_id)
           SELECT ?, person_id FROM group_members WHERE group_id = ?""",
        (target_id, source_id),
    )
    conn.execute("DELETE FROM group_members WHERE group_id = ?", (source_id,))
    conn.execute(
        """INSERT OR IGNORE INTO gift_to (gift_id, person_id, position)
           SELECT gift_id, ?, position FROM gift_to WHERE person_id = ?""",
        (target_id, source_id),
    )
    conn.execute("DELETE FROM gift_to WHERE person_id = ?", (source_id,))
    conn.execute("UPDATE ideas SET person_id = ? WHERE person_id = ?", (target_id, source_id))
    if src["notes"].strip():
        notes = "\n".join(n for n in (tgt["notes"].strip(), src["notes"].strip()) if n)
        conn.execute("UPDATE people SET notes = ? WHERE id = ?", (notes, target_id))
    conn.execute("DELETE FROM people WHERE id = ?", (source_id,))


def delete_person(conn: sqlite3.Connection, person_id: int) -> None:
    p = get_person(conn, person_id)
    if p["gifts_from"] or p["gifts_to"]:
        raise ValueError(
            f"{p['name']} is on {p['gifts_from'] + p['gifts_to']} gift(s); merge instead"
        )
    ideas = conn.execute("SELECT count(*) FROM ideas WHERE person_id = ?", (person_id,)).fetchone()
    if ideas[0]:
        raise ValueError(f"{p['name']} has {ideas[0]} gift idea(s) on the Plan page; remove those")
    conn.execute("DELETE FROM people WHERE id = ?", (person_id,))


def resolve_name(conn: sqlite3.Connection, name: str, create_missing: bool) -> sqlite3.Row:
    """Alias row for `name`, creating a new person if allowed."""
    row = find_alias(conn, name)
    if row:
        return row
    if not create_missing:
        raise NotFound(f"Unknown person '{clean_name(name)}'")
    create_person(conn, name)
    return find_alias(conn, name)
