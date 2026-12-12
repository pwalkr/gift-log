#!/usr/bin/env python3
"""One-time import of a Google Sheets CSV export into Gift Log.

    python scripts/import_csv.py import/gifts.csv            # interactive
    python scripts/import_csv.py import/gifts.csv --dry-run  # just show the plan

What it does:
  1. Reads the CSV and guesses which column is year / event / item / from / to /
     notes (override with --map, e.g. --map item=Present --map from="Given by").
  2. Splits multi-person cells ("Mom & Dad", "Emma, Leo").
  3. Finds names that look like the same person ("Grandma" / "Grandma Smith",
     "Nana" / "nana", or close to someone already in the database) and asks you
     whether to merge them, and which name to show.
  4. Shows a summary and asks for a final yes before writing anything.

Re-running is safe: each row gets a stable client_id, so rows already imported
are skipped.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402
from app import gifts as gifts_mod  # noqa: E402
from app import people as people_mod  # noqa: E402

GUESSES = {
    "year": ["year", "yr", "date", "when"],
    "event": ["event", "occasion", "holiday", "type"],
    "item": ["item", "gift", "present", "what", "description"],
    "from": ["from", "giver", "given by", "who from", "sender", "who"],
    "to": ["to", "recipient", "for", "kid", "child", "given to"],
    "notes": ["notes", "note", "comments", "comment"],
}
EVENT_MAP = {
    "christmas": "Christmas",
    "xmas": "Christmas",
    "x-mas": "Christmas",
    "birthday": "Birthday",
    "bday": "Birthday",
    "b-day": "Birthday",
}
DEFAULT_SPLIT = r"\s*(?:,|&|\+|/|;|\band\b)\s*"


# ------------------------------------------------------------------ parsing


def guess_columns(header: list[str], overrides: dict[str, str]) -> dict[str, str | None]:
    norm = {h.strip().lower(): h for h in header}
    cols: dict[str, str | None] = {}
    for field, cands in GUESSES.items():
        if field in overrides:
            if overrides[field] not in header:
                sys.exit(f"--map {field}={overrides[field]!r}: no such column. Columns: {header}")
            cols[field] = overrides[field]
            continue
        cols[field] = next((norm[c] for c in cands if c in norm), None)
        if cols[field] is None:  # fuzzy: header contains a candidate word
            cols[field] = next(
                (
                    h
                    for h in header
                    for c in cands
                    if re.search(rf"\b{re.escape(c)}\b", h.lower()) and h not in cols.values()
                ),
                None,
            )
    return cols


def parse_year(v: str) -> int | None:
    v = (v or "").strip()
    m = re.search(r"\b(19|20)\d\d\b", v)
    if m:
        return int(m.group(0))
    for fmt in ("%m/%d/%y", "%d/%m/%y"):
        try:
            return datetime.strptime(v, fmt).year
        except ValueError:
            pass
    return None


def parse_event(v: str) -> tuple[str, str]:
    raw = (v or "").strip()
    key = raw.lower()
    for word, ev in EVENT_MAP.items():
        if word in key:
            return ev, ""
    return ("Other", raw) if raw else ("", "")


def split_names(v: str, pattern: str) -> list[str]:
    return [people_mod.clean_name(n) for n in re.split(pattern, v or "") if n.strip()]


# ------------------------------------------------------------------ merging


class UnionFind:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        self.parent[self.find(a)] = self.find(b)


def looks_similar(a: str, b: str) -> bool:
    la, lb = a.lower(), b.lower()
    if la == lb:
        return False  # case-only differences are merged automatically
    wa, wb = la.split(), lb.split()
    if wa[0] == wb[0] and (len(wa) == 1 or len(wb) == 1):
        return True  # "Grandma" vs "Grandma Smith"
    return difflib.SequenceMatcher(None, la, lb).ratio() >= 0.85


def ask(prompt: str, choices: str, assume: str | None) -> str:
    if assume is not None:
        print(f"{prompt} {assume}")
        return assume
    while True:
        ans = input(f"{prompt} ").strip().lower()
        if ans in choices.split("/") or (ans == "" and "" in choices.split("/")):
            return ans


# ------------------------------------------------------------------ main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("csv", type=Path)
    ap.add_argument("--db", default=os.environ.get("DB_PATH", "./data/gifts.db"))
    ap.add_argument(
        "--map",
        action="append",
        default=[],
        metavar="FIELD=COLUMN",
        help="force a column, e.g. --map item='Gift idea'",
    )
    ap.add_argument(
        "--split", default=DEFAULT_SPLIT, help="regex used to split several names in one cell"
    )
    ap.add_argument("--default-year", type=int, help="year for rows without one")
    ap.add_argument("--default-event", default="Other", choices=gifts_mod.EVENTS)
    ap.add_argument("--entered-by", default="import")
    ap.add_argument("--dry-run", action="store_true", help="show the plan, write nothing")
    ap.add_argument(
        "--no-merge-prompts",
        action="store_true",
        help="never merge similar names (still asks for the final yes)",
    )
    ap.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)  # for tests
    args = ap.parse_args(argv)

    overrides = {}
    for m in args.map:
        k, _, v = m.partition("=")
        if k not in GUESSES or not v:
            sys.exit(f"bad --map {m!r}; fields: {', '.join(GUESSES)}")
        overrides[k] = v

    with args.csv.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        rows = list(reader)
    cols = guess_columns(header, overrides)
    print(f"Read {len(rows)} rows from {args.csv}")
    for field, col in cols.items():
        print(f"  {field:>6} <- {col!r}")
    if not cols["item"]:
        sys.exit("Couldn't find the item column; pass --map item=<column name>")

    # ---- parse rows
    parsed, problems = [], []
    for i, r in enumerate(rows, start=2):  # row 1 is the header

        def get(k: str, r: dict = r) -> str:
            return (r.get(cols[k]) or "").strip() if cols[k] else ""

        item = get("item")
        if not item:
            if any((v or "").strip() for v in r.values()):
                problems.append(f"row {i}: no item, skipped")
            continue
        year = parse_year(get("year")) or args.default_year
        if not year:
            problems.append(f"row {i}: no year for {item!r}, skipped (use --default-year)")
            continue
        event, note = parse_event(get("event"))
        parsed.append(
            {
                "row": i,
                "year": year,
                "event": event or args.default_event,
                "event_note": note,
                "item": item,
                "notes": get("notes"),
                "from": split_names(get("from"), args.split),
                "to": split_names(get("to"), args.split),
                "client_id": "import:"
                + hashlib.sha1(repr(sorted(r.items())).encode("utf-8")).hexdigest()[:24],
            }
        )
    for p in problems:
        print("  !", p)

    conn = db.connect(args.db)
    db.migrate(conn)

    # ---- names: collapse case variants, then ask about look-alikes
    counts = Counter(n for g in parsed for n in g["from"] + g["to"])
    by_lower: dict[str, Counter] = defaultdict(Counter)
    for n, c in counts.items():
        by_lower[n.lower()][n] += c
    spelling = {low: c.most_common(1)[0][0] for low, c in by_lower.items()}
    names = sorted(spelling.values(), key=str.lower)

    existing = {
        r["alias"].lower(): r
        for r in conn.execute(
            """SELECT a.alias, p.id AS person_id, p.name
                 FROM aliases a JOIN people p ON p.id = a.person_id"""
        )
    }
    uf = UnionFind()
    display: dict[str, str] = {}  # group root -> chosen display name
    link_existing: dict[str, int] = {}  # name -> existing person id
    assume = "y" if args.yes else None

    if not args.no_merge_prompts:
        print("\nChecking for names that might be the same person…")
        for n in names:
            if n.lower() in existing:
                continue
            for e in existing.values():
                if looks_similar(n, e["alias"]):
                    ans = ask(
                        f"  '{n}' (new) looks like '{e['alias']}' (already = {e['name']}). "
                        "Same person? [y/N]",
                        "y/n/",
                        None if not args.yes else "n",
                    )
                    if ans == "y":
                        link_existing[n] = e["person_id"]
                        break
        pending = [n for n in names if n.lower() not in existing and n not in link_existing]
        for i, a in enumerate(pending):
            for b in pending[i + 1 :]:
                if uf.find(a) == uf.find(b) or not looks_similar(a, b):
                    continue
                ans = ask(
                    f"  Are '{a}' ({counts_for(a, by_lower)}x) and '{b}' "
                    f"({counts_for(b, by_lower)}x) the same person? [y/N]",
                    "y/n/",
                    None if not args.yes else "n",
                )
                if ans == "y":
                    ra, rb = uf.find(a), uf.find(b)
                    cur = display.get(ra, a), display.get(rb, b)
                    pick = ask(
                        f"    Show them as [1] {cur[0]}  [2] {cur[1]}?", "1/2/", assume and "1"
                    )
                    uf.union(a, b)
                    display[uf.find(a)] = cur[1] if pick == "2" else cur[0]

    # ---- build the plan
    groups: dict[str, list[str]] = defaultdict(list)
    for n in names:
        if n.lower() in existing or n in link_existing:
            continue
        groups[uf.find(n)].append(n)
    new_people = {root: display.get(root, members[0]) for root, members in groups.items()}
    new_aliases = sum(len(m) - 1 for m in groups.values()) + len(link_existing)
    already = sum(1 for g in parsed if gifts_mod.find_by_client_id(conn, g["client_id"]))
    to_write = [g for g in parsed if not gifts_mod.find_by_client_id(conn, g["client_id"])]

    print("\nPlan:")
    print(
        f"  gifts to import:   {len(to_write)}"
        + (f" ({already} already imported, skipped)" if already else "")
    )
    print(f"  new people:        {len(new_people)}")
    for root, name in sorted(new_people.items(), key=lambda kv: kv[1].lower()):
        others = [m for m in groups[root] if m != name]
        print(f"    {name}" + (f"  (aka {', '.join(others)})" if others else ""))
    print(f"  extra aliases:     {new_aliases}")
    for n, pid in link_existing.items():
        owner = conn.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()[0]
        print(f"    {n} -> existing {owner}")
    if args.dry_run:
        print("\nDry run: nothing written.")
        return 0
    if not to_write:
        print("\nNothing to import.")
        return 0
    if ask("\nWrite this to the database? [y/N]", "y/n/", assume) != "y":
        print("Aborted; nothing written.")
        return 1

    # ---- write everything in one transaction
    with db.transaction(conn):
        for root, name in new_people.items():
            pid = people_mod.create_person(conn, name)
            for m in groups[root]:
                if m.lower() != name.lower():
                    people_mod.add_alias(conn, pid, m)
        for n, pid in link_existing.items():
            people_mod.add_alias(conn, pid, n)
        for g in to_write:
            gifts_mod.create_gift(
                conn,
                {
                    "year": g["year"],
                    "event": g["event"],
                    "event_note": g["event_note"],
                    "item": g["item"],
                    "notes": g["notes"],
                    "client_id": g["client_id"],
                    "from_names": g["from"],
                    "to_names": g["to"],
                },
                args.entered_by,
            )
    print(f"Imported {len(to_write)} gifts.")
    return 0


def counts_for(name: str, by_lower: dict[str, Counter]) -> int:
    return sum(by_lower[name.lower()].values())


if __name__ == "__main__":
    raise SystemExit(main())
