"""Alias resolution and people management (service layer)."""

import sqlite3

import pytest

from app import db
from app import gifts as gifts_mod
from app import people as P
from app.search import resolve_phrase, search


def add_person(conn, name, *aliases):
    with db.transaction(conn):
        pid = P.create_person(conn, name)
        for a in aliases:
            P.add_alias(conn, pid, a)
    return pid


def add_gift(conn, item, frm=(), to=(), year=2025, event="Christmas"):
    with db.transaction(conn):
        return gifts_mod.create_gift(
            conn,
            {
                "year": year,
                "event": event,
                "item": item,
                "from_names": list(frm),
                "to_names": list(to),
            },
            "test",
        )


def test_person_gets_name_alias(conn):
    pid = add_person(conn, "Margaret Smith")
    row = P.find_alias(conn, "margaret smith")
    assert row["person_id"] == pid
    assert row["alias"] == "Margaret Smith"


def test_alias_is_case_insensitive_unique(conn):
    a = add_person(conn, "Margaret", "Nana")
    b = add_person(conn, "Bob")
    with pytest.raises(P.Conflict) as e, db.transaction(conn):
        P.add_alias(conn, b, "NANA")
    assert e.value.person["id"] == a
    # re-adding to the same person is a no-op
    with db.transaction(conn):
        P.add_alias(conn, a, "nana")


def test_cannot_create_person_named_like_existing_alias(conn):
    add_person(conn, "Margaret", "Nana")
    with pytest.raises(P.Conflict), db.transaction(conn):
        P.create_person(conn, "nana")


def test_db_enforces_alias_uniqueness_even_without_app_checks(conn):
    add_person(conn, "Nana")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO people (name) VALUES ('NANA')")


def test_suggest_ranking(conn):
    add_person(conn, "Margaret", "Nana")
    add_person(conn, "Banana Joe")
    add_person(conn, "Nancy")
    res = P.suggest(conn, "nan")
    names = [r["alias"] for r in res]
    # prefix matches before word-prefix before substring
    assert names[:2] == sorted(["Nana", "Nancy"])
    assert names[-1] == "Banana Joe"
    exact = P.suggest(conn, "nana")
    assert exact[0]["alias"] == "Nana" and exact[0]["exact"]
    assert exact[0]["name"] == "Margaret"


def test_suggest_escapes_wildcards(conn):
    add_person(conn, "Mom")
    assert P.suggest(conn, "%") == []
    assert P.suggest(conn, "_") == []


def test_match_people_word_prefix(conn):
    bee = add_person(conn, "Aunt Bee")
    assert P.match_people(conn, "bee") == [bee]
    assert P.match_people(conn, "aunt b") == [bee]
    assert P.match_people(conn, "ee") == []  # no mid-word matches in search


def test_match_people_exact_wins(conn):
    mom = add_person(conn, "Mom")
    add_person(conn, "Mommy B")
    assert P.match_people(conn, "mom") == [mom]


def test_resolve_phrase_longest_prefix(conn):
    mom = add_person(conn, "Mom")
    assert resolve_phrase(conn, ["mom", "lego"]) == ([mom], ["lego"])
    bee = add_person(conn, "Aunt Bee")
    assert resolve_phrase(conn, ["aunt", "bee"]) == ([bee], [])


def test_gift_rolls_up_to_person_across_aliases(conn):
    add_person(conn, "Margaret", "Nana", "Grandma")
    add_gift(conn, "Lego castle", frm=["Nana"])
    add_gift(conn, "Socks", frm=["Grandma"])
    add_gift(conn, "Book", frm=["Margaret"])
    res = search(conn, "from nana")
    assert {g["item"] for g in res["results"]} == {"Lego castle", "Socks", "Book"}
    lego = next(g for g in res["results"] if g["item"] == "Lego castle")
    assert lego["from"][0]["alias"] == "Nana"
    assert lego["from"][0]["name"] == "Margaret"


def test_rename_keeps_old_name_as_alias(conn):
    pid = add_person(conn, "Nana")
    add_gift(conn, "Puzzle", frm=["Nana"])
    with db.transaction(conn):
        P.update_person(conn, pid, name="Margaret")
    aliases = {a["alias"] for a in P.get_person(conn, pid)["aliases"]}
    assert aliases == {"Nana", "Margaret"}
    g = search(conn, "puzzle")["results"][0]
    assert g["from"][0] == {
        "alias_id": g["from"][0]["alias_id"],
        "alias": "Nana",
        "person_id": pid,
        "name": "Margaret",
        "kind": "person",
    }


def test_rename_case_only(conn):
    pid = add_person(conn, "nana")
    with db.transaction(conn):
        P.update_person(conn, pid, name="Nana")
    assert [a["alias"] for a in P.get_person(conn, pid)["aliases"]] == ["Nana"]


def test_rename_conflict(conn):
    add_person(conn, "Bob")
    pid = add_person(conn, "Rob")
    with pytest.raises(P.Conflict), db.transaction(conn):
        P.update_person(conn, pid, name="bob")


def test_delete_alias_moves_gifts_to_name(conn):
    pid = add_person(conn, "Margaret", "Nana")
    add_gift(conn, "Scarf", frm=["Nana"])
    nana = P.find_alias(conn, "Nana")["alias_id"]
    with db.transaction(conn):
        P.delete_alias(conn, nana)
    g = search(conn, "scarf")["results"][0]
    assert g["from"][0]["alias"] == "Margaret"
    assert g["from"][0]["person_id"] == pid


def test_cannot_delete_name_alias(conn):
    add_person(conn, "Margaret")
    aid = P.find_alias(conn, "Margaret")["alias_id"]
    with pytest.raises(ValueError), db.transaction(conn):
        P.delete_alias(conn, aid)


def test_merge(conn):
    nana = add_person(conn, "Nana")
    grandma = add_person(conn, "Grandma Smith", "Gma")
    emma = add_person(conn, "Emma")
    add_gift(conn, "Train", frm=["Grandma Smith"], to=["Emma"])
    add_gift(conn, "Doll", frm=["Gma"], to=["Grandma Smith"])
    add_gift(conn, "Card", frm=["Emma"], to=["Nana", "Grandma Smith"])
    with db.transaction(conn):
        P.merge_people(conn, nana, grandma)
    assert conn.execute("SELECT count(*) FROM people WHERE id = ?", (grandma,)).fetchone()[0] == 0
    p = P.get_person(conn, nana)
    assert {a["alias"] for a in p["aliases"]} == {"Nana", "Grandma Smith", "Gma"}
    assert p["gifts_from"] == 2
    assert p["gifts_to"] == 2  # Doll + Card (deduped)
    train = search(conn, "train")["results"][0]
    assert train["from"][0]["alias"] == "Grandma Smith"
    assert train["from"][0]["name"] == "Nana"
    card = search(conn, "card")["results"][0]
    assert [t["name"] for t in card["to"]] == ["Nana"]
    assert emma


def test_delete_person_with_gifts_refused(conn):
    add_person(conn, "Mom")
    add_gift(conn, "Mug", frm=["Mom"])
    pid = P.find_alias(conn, "Mom")["person_id"]
    with pytest.raises(ValueError), db.transaction(conn):
        P.delete_person(conn, pid)


def test_resolve_name_create_missing(conn):
    with pytest.raises(P.NotFound):
        P.resolve_name(conn, "Aunt Bee", create_missing=False)
    with db.transaction(conn):
        row = P.resolve_name(conn, "  Aunt   Bee ", create_missing=True)
    assert row["alias"] == "Aunt Bee"


def test_people_sorted_by_recent_frequency(conn):
    add_person(conn, "Old Friend")
    add_person(conn, "New Friend")
    add_person(conn, "Aaron Nobody")
    add_person(conn, "Emma")
    for i in range(10):  # many gifts, long ago
        add_gift(conn, f"old {i}", frm=["Old Friend"], to=["Emma"], year=2014)
    for i in range(2):  # a couple this year
        add_gift(conn, f"new {i}", frm=["New Friend"], to=["Emma"], year=2026)
    names = [p["name"] for p in P.list_people(conn, this_year=2026)]
    assert names == ["Emma", "New Friend", "Old Friend", "Aaron Nobody"]
    people = {p["name"]: p for p in P.list_people(conn, this_year=2026)}
    assert people["New Friend"]["score"] == 2.0
    assert people["New Friend"]["last_year"] == 2026
    assert people["Aaron Nobody"]["score"] == 0 and people["Aaron Nobody"]["last_year"] is None
