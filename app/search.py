"""Search: a small query parser plus the SQL that runs it.

Examples the parser understands:
    lego                    -> free text (item/notes FTS prefix, aliases)
    nana 2025               -> free text "nana" + year 2025
    from mom last year      -> from-person "mom", year = current - 1
    christmas 2024          -> event Christmas, year 2024
    to emma bday            -> to-person "emma", event Birthday
    last christmas          -> event Christmas, year = current - 1
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from . import people as people_mod
from .db import like_escape

EVENT_WORDS = {
    "christmas": "Christmas",
    "xmas": "Christmas",
    "x-mas": "Christmas",
    "christmases": "Christmas",
    "birthday": "Birthday",
    "birthdays": "Birthday",
    "bday": "Birthday",
    "b-day": "Birthday",
    "bdays": "Birthday",
    "other": "Other",
}
FROM_WORDS = {"from", "by"}
TO_WORDS = {"to", "for"}
STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "in",
    "on",
    "of",
    "gift",
    "gifts",
    "present",
    "presents",
    "what",
    "did",
    "give",
    "gave",
}
YEAR_RE = re.compile(r"^(19|20)\d\d$")
TOKEN_RE = re.compile(r"[\w'’\-]+", re.UNICODE)


@dataclass
class ParsedQuery:
    years: list[int] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    from_phrases: list[list[str]] = field(default_factory=list)
    to_phrases: list[list[str]] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.years or self.events or self.from_phrases or self.to_phrases or self.terms)


def _strip_possessive(tok: str) -> str:
    for suffix in ("'s", "’s"):
        if tok.endswith(suffix) and len(tok) > len(suffix):
            return tok[: -len(suffix)]
    return tok.strip("'’-")


def parse_query(q: str, today: date | None = None) -> ParsedQuery:
    today = today or date.today()
    toks = [_strip_possessive(t) for t in TOKEN_RE.findall((q or "").lower())]
    toks = [t for t in toks if t]
    pq = ParsedQuery()

    def add_year(y: int) -> None:
        if y not in pq.years:
            pq.years.append(y)

    def add_event(e: str) -> None:
        if e not in pq.events:
            pq.events.append(e)

    def special_len(i: int) -> int:
        """Length of a filter token sequence at i (0 if it's a plain word)."""
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if t in ("this", "last") and nxt is not None and (nxt == "year" or nxt in EVENT_WORDS):
            return 2
        if YEAR_RE.match(t) or t in EVENT_WORDS or t in FROM_WORDS or t in TO_WORDS:
            return 1
        return 0

    i = 0
    while i < len(toks):
        t = toks[i]
        n = special_len(i)
        if n == 2:
            year = today.year if t == "this" else today.year - 1
            add_year(year)
            if toks[i + 1] in EVENT_WORDS:
                add_event(EVENT_WORDS[toks[i + 1]])
            i += 2
        elif n == 1 and YEAR_RE.match(t):
            add_year(int(t))
            i += 1
        elif n == 1 and t in EVENT_WORDS:
            add_event(EVENT_WORDS[t])
            i += 1
        elif n == 1:  # from / to keyword: collect the following plain words
            j = i + 1
            words = []
            while j < len(toks) and special_len(j) == 0:
                if toks[j] not in STOPWORDS:
                    words.append(toks[j])
                j += 1
            if words:
                (pq.from_phrases if t in FROM_WORDS else pq.to_phrases).append(words)
            i = j
        else:
            if t not in STOPWORDS:
                pq.terms.append(t)
            i += 1
    return pq


def resolve_phrase(conn: sqlite3.Connection, words: list[str]) -> tuple[list[int], list[str]]:
    """Match the longest leading run of `words` to people.

    Returns (person_ids, leftover_words). "from mom lego" -> mom's id, ["lego"].
    If even the first word matches nobody, person_ids is empty.
    """
    for n in range(len(words), 0, -1):
        ids = people_mod.match_people(conn, " ".join(words[:n]))
        if ids:
            return ids, words[n:]
    return [], words[1:]


@dataclass
class _GroupCtx:
    include_members: bool
    direct: set[int] = field(default_factory=set)  # ids matched by the query itself
    via: dict[int, set[int]] = field(default_factory=dict)  # group -> matched members
    groups_hit: set[int] = field(default_factory=set)  # groups matched directly


def _expand(conn: sqlite3.Connection, ids: list[int], ctx: _GroupCtx) -> list[int]:
    """Widen matched ids for group semantics.

    - A matched person also matches the groups they belong to (tagged "with <group>").
    - A matched group matches its members only when include_members is on.
    """
    ctx.direct.update(ids)
    kinds = people_mod.kinds_of(conn, ids)
    out = set(ids)
    persons = [i for i in ids if kinds.get(i) == "person"]
    groups = [i for i in ids if kinds.get(i) == "group"]
    for g, members in people_mod.groups_of(conn, persons).items():
        ctx.via.setdefault(g, set()).update(members)
        out.add(g)
    if groups:
        ctx.groups_hit.update(groups)
        if ctx.include_members:
            out.update(people_mod.members_of(conn, groups))
    return sorted(out)


def _fts_query(term: str) -> str:
    return '"' + term.replace('"', '""') + '"*'


def search(
    conn: sqlite3.Connection,
    q: str,
    limit: int = 200,
    today: date | None = None,
    include_members: bool = False,
) -> dict:
    pq = parse_query(q, today)
    ctx = _GroupCtx(include_members)
    where: list[str] = []
    params: list = []
    summary: dict = {"years": pq.years, "events": pq.events, "from": [], "to": [], "terms": []}
    impossible = False

    if pq.years:
        where.append(f"g.year IN ({','.join('?' * len(pq.years))})")
        params += pq.years
    if pq.events:
        where.append(f"g.event IN ({','.join('?' * len(pq.events))})")
        params += pq.events

    terms = list(pq.terms)
    for side, phrases in (("from", pq.from_phrases), ("to", pq.to_phrases)):
        for words in phrases:
            ids, leftover = resolve_phrase(conn, words)
            terms += leftover
            matched = " ".join(words[: len(words) - len(leftover)]) if ids else words[0]
            names = (
                [
                    r[0]
                    for r in conn.execute(
                        f"SELECT name FROM people WHERE id IN ({','.join('?' * len(ids))})", ids
                    )
                ]
                if ids
                else []
            )
            summary[side].append({"text": matched, "people": names})
            if not ids:
                impossible = True
                continue
            ids = _expand(conn, ids, ctx)
            marks = ",".join("?" * len(ids))
            if side == "from":
                where.append(
                    f"""g.id IN (SELECT gf.gift_id FROM gift_from gf
                                   JOIN aliases a ON a.id = gf.alias_id
                                  WHERE a.person_id IN ({marks}))"""
                )
            else:
                where.append(f"g.id IN (SELECT gift_id FROM gift_to WHERE person_id IN ({marks}))")
            params += ids

    for t in terms:
        summary["terms"].append(t)
        ors = ["g.id IN (SELECT rowid FROM gifts_fts WHERE gifts_fts MATCH ?)"]
        params.append(_fts_query(t))
        e = like_escape(t)
        if len(t) >= 3:  # substring fallback ("saur" -> "dinosaur")
            ors.append(r"g.item LIKE ? ESCAPE '\'")
            params.append("%" + e + "%")
        ors.append(r"(g.event_note LIKE ? ESCAPE '\' OR g.event_note LIKE ? ESCAPE '\')")
        params += [e + "%", "% " + e + "%"]
        ids = people_mod.match_people(conn, t)
        if ids:
            ids = _expand(conn, ids, ctx)
            marks = ",".join("?" * len(ids))
            ors.append(
                f"""g.id IN (SELECT gf.gift_id FROM gift_from gf
                               JOIN aliases a ON a.id = gf.alias_id
                              WHERE a.person_id IN ({marks}))"""
            )
            params += ids
            ors.append(f"g.id IN (SELECT gift_id FROM gift_to WHERE person_id IN ({marks}))")
            params += ids
        where.append("(" + " OR ".join(ors) + ")")

    group_names = (
        dict(
            conn.execute(
                f"SELECT id, name FROM people WHERE id IN ({','.join('?' * len(ctx.groups_hit))})",
                sorted(ctx.groups_hit),
            ).fetchall()
        )
        if ctx.groups_hit
        else {}
    )
    summary["groups"] = sorted(group_names.values(), key=str.lower)
    summary["include_members"] = include_members
    if impossible:
        return {"parsed": summary, "total": 0, "results": []}

    sql = "SELECT g.* FROM gifts g"
    if where:
        sql += " WHERE " + " AND ".join(where)
    count = conn.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
    sql += " ORDER BY g.year DESC, g.entered_at DESC, g.id DESC LIMIT ?"
    rows = conn.execute(sql, params + [limit]).fetchall()
    results = hydrate(conn, rows)
    # Tag gifts that matched only because a searched person is in a group on them.
    via = {g: m for g, m in ctx.via.items() if g not in ctx.direct}
    for g in results:
        parties = g["from"] + g["to"]
        if any(p["person_id"] in ctx.direct for p in parties):
            g["via_groups"] = []  # matched the searched person directly
        else:
            g["via_groups"] = list(
                dict.fromkeys(p["name"] for p in parties if p["person_id"] in via)
            )
    return {"parsed": summary, "total": count, "results": results}


def hydrate(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict]:
    """Turn gift rows into API dicts with from/to lists."""
    gifts = [dict(r) for r in rows]
    if not gifts:
        return []
    ids = [g["id"] for g in gifts]
    marks = ",".join("?" * len(ids))
    froms: dict[int, list] = {i: [] for i in ids}
    tos: dict[int, list] = {i: [] for i in ids}
    for r in conn.execute(
        f"""SELECT gf.gift_id, a.id AS alias_id, a.alias, p.id AS person_id, p.name, p.kind
              FROM gift_from gf JOIN aliases a ON a.id = gf.alias_id
              JOIN people p ON p.id = a.person_id
             WHERE gf.gift_id IN ({marks}) ORDER BY gf.position, a.alias""",
        ids,
    ):
        froms[r["gift_id"]].append(
            {
                "alias_id": r["alias_id"],
                "alias": r["alias"],
                "person_id": r["person_id"],
                "name": r["name"],
                "kind": r["kind"],
            }
        )
    for r in conn.execute(
        f"""SELECT gt.gift_id, p.id AS person_id, p.name, p.kind
              FROM gift_to gt JOIN people p ON p.id = gt.person_id
             WHERE gt.gift_id IN ({marks}) ORDER BY gt.position, p.name""",
        ids,
    ):
        tos[r["gift_id"]].append(
            {"person_id": r["person_id"], "name": r["name"], "kind": r["kind"]}
        )
    for g in gifts:
        g["from"] = froms[g["id"]]
        g["to"] = tos[g["id"]]
        g["photo_url"] = f"/photos/{g['photo_path']}" if g.get("photo_path") else None
        g.pop("client_id", None)
    return gifts
