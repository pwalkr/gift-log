"""Groups: schema rules, membership, conversion, merge, search semantics, API."""

import shutil
import sqlite3

import pytest

from app import db
from app import gifts as gifts_mod
from app import people as P
from app.search import search


def person(conn, name, kind="person", members=()):
    with db.transaction(conn):
        return P.create_person(conn, name, kind=kind, member_ids=list(members))


def gift(conn, item, frm=(), to=(), year=2025):
    with db.transaction(conn):
        return gifts_mod.create_gift(
            conn,
            {
                "year": year,
                "event": "Christmas",
                "item": item,
                "from_names": list(frm),
                "to_names": list(to),
            },
            None,
        )


@pytest.fixture
def family(conn):
    """Nana and Grandpa are in "The Grandparents"; Emma is not in any group."""
    ids = {n: person(conn, n) for n in ("Nana", "Grandpa", "Emma", "Leo")}
    ids["The Grandparents"] = person(
        conn, "The Grandparents", "group", [ids["Nana"], ids["Grandpa"]]
    )
    ids["Empty Group"] = person(conn, "Empty Group", "group")
    gift(conn, "Train", frm=["The Grandparents"], to=["Emma"])
    gift(conn, "Scarf", frm=["Nana"], to=["Emma"])
    gift(conn, "Tools", frm=["Grandpa"], to=["Leo"])
    gift(conn, "Card", frm=["Emma"], to=["The Grandparents"])
    return ids


def items(res):
    return sorted(g["item"] for g in res["results"])


# ------------------------------------------------------------ schema / service


def test_migration_upgrades_existing_db(tmp_path):
    """A v1 database (like an imported one) gets kind='person' for everyone."""
    v1 = tmp_path / "v1"
    v1.mkdir()
    shutil.copy(db.MIGRATIONS_DIR / "001_initial.sql", v1)
    conn = db.connect(tmp_path / "g.db")
    db.migrate(conn, v1)
    conn.execute("INSERT INTO people (name) VALUES ('Nana')")
    assert db.migrate(conn) == [2, 3, 4, 5]
    assert conn.execute("SELECT kind FROM people").fetchone()[0] == "person"
    assert db.migrate(conn) == []


def test_group_has_alias_and_members(conn, family):
    g = P.get_person(conn, family["The Grandparents"])
    assert g["kind"] == "group"
    assert [m["name"] for m in g["members"]] == ["Grandpa", "Nana"]
    assert P.find_alias(conn, "the grandparents")["kind"] == "group"
    nana = P.get_person(conn, family["Nana"])
    assert [x["name"] for x in nana["groups"]] == ["The Grandparents"]
    assert P.get_person(conn, family["Empty Group"])["members"] == []


def test_no_groups_in_groups(conn, family):
    with pytest.raises(ValueError), db.transaction(conn):
        P.add_member(conn, family["The Grandparents"], family["Empty Group"])
    with pytest.raises(ValueError), db.transaction(conn):
        P.add_member(conn, family["Nana"], family["Emma"])  # Nana isn't a group
    # The database enforces it too.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO group_members VALUES (?, ?)",
            (family["The Grandparents"], family["Empty Group"]),
        )


def test_membership_add_remove_idempotent(conn, family):
    g = family["Empty Group"]
    with db.transaction(conn):
        P.add_member(conn, g, family["Leo"])
        P.add_member(conn, g, family["Leo"])
    assert [m["name"] for m in P.get_person(conn, g)["members"]] == ["Leo"]
    with db.transaction(conn):
        P.remove_member(conn, g, family["Leo"])
    assert P.get_person(conn, g)["members"] == []


def test_convert_person_to_group_and_back(conn, family):
    nana = family["Nana"]
    with db.transaction(conn):
        P.set_kind(conn, nana, "group")
    p = P.get_person(conn, nana)
    assert p["kind"] == "group" and p["groups"] == []  # left The Grandparents
    assert p["gifts_from"] == 1  # gifts untouched
    with db.transaction(conn):
        P.add_member(conn, nana, family["Emma"])
        P.set_kind(conn, nana, "person")
    p = P.get_person(conn, nana)
    assert p["kind"] == "person" and p["members"] == []


def test_kind_triggers_block_bad_raw_updates(conn, family):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE people SET kind = 'person' WHERE id = ?", (family["The Grandparents"],)
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE people SET kind = 'group' WHERE id = ?", (family["Nana"],))


def test_merge_requires_same_kind(conn, family):
    with pytest.raises(ValueError), db.transaction(conn):
        P.merge_people(conn, family["The Grandparents"], family["Leo"])


def test_merge_moves_memberships(conn, family):
    # A duplicate "Gran" who is also in a group gets folded into Nana.
    gran = person(conn, "Gran")
    other = person(conn, "Cousins", "group", [gran])
    with db.transaction(conn):
        P.merge_people(conn, family["Nana"], gran)
    nana = P.get_person(conn, family["Nana"])
    assert sorted(g["name"] for g in nana["groups"]) == ["Cousins", "The Grandparents"]
    # Merging groups moves members.
    with db.transaction(conn):
        P.merge_people(conn, family["The Grandparents"], other)
    g = P.get_person(conn, family["The Grandparents"])
    assert [m["name"] for m in g["members"]] == ["Grandpa", "Nana"]


def test_deleting_member_cascades(conn, family):
    lonely = person(conn, "Lonely")
    with db.transaction(conn):
        P.add_member(conn, family["Empty Group"], lonely)
        P.delete_person(conn, lonely)
    assert P.get_person(conn, family["Empty Group"])["members"] == []


# ------------------------------------------------------------ search


def test_person_search_includes_group_gifts_tagged(conn, family):
    res = search(conn, "nana")
    assert items(res) == ["Card", "Scarf", "Train"]
    by_item = {g["item"]: g for g in res["results"]}
    assert by_item["Train"]["via_groups"] == ["The Grandparents"]
    assert by_item["Card"]["via_groups"] == ["The Grandparents"]
    assert by_item["Scarf"]["via_groups"] == []
    assert res["parsed"]["groups"] == []


def test_from_person_includes_group_gifts(conn, family):
    assert items(search(conn, "from grandpa")) == ["Tools", "Train"]
    assert items(search(conn, "to nana")) == ["Card"]


def test_group_search_with_and_without_members(conn, family):
    res = search(conn, "from the grandparents")
    assert items(res) == ["Train"]
    assert res["parsed"]["groups"] == ["The Grandparents"]
    assert res["results"][0]["via_groups"] == []
    res = search(conn, "from the grandparents", include_members=True)
    assert items(res) == ["Scarf", "Tools", "Train"]
    assert res["parsed"]["include_members"] is True


def test_hydrate_includes_kind(conn, family):
    train = search(conn, "train")["results"][0]
    assert train["from"][0]["kind"] == "group"
    assert train["to"][0]["kind"] == "person"


def test_suggest_and_recent_include_kind(conn, family):
    s = P.suggest(conn, "grand")
    assert {r["alias"]: r["kind"] for r in s} == {
        "Grandpa": "person",
        "The Grandparents": "group",
    }
    assert {r["name"]: r["kind"] for r in P.recent(conn, "from")}["The Grandparents"] == "group"


# ------------------------------------------------------------ API


def test_group_api(client):
    nana = client.post("/api/people", json={"name": "Nana"}).json()
    r = client.post(
        "/api/people", json={"name": "Smiths", "kind": "group", "member_ids": [nana["id"]]}
    )
    assert r.status_code == 201
    g = r.json()
    assert g["kind"] == "group" and [m["name"] for m in g["members"]] == ["Nana"]

    bob = client.post("/api/people", json={"name": "Bob"}).json()
    r = client.post(f"/api/people/{g['id']}/members", json={"person_id": bob["id"]})
    assert r.status_code == 201 and len(r.json()["members"]) == 2
    r = client.delete(f"/api/people/{g['id']}/members/{bob['id']}")
    assert [m["name"] for m in r.json()["members"]] == ["Nana"]

    # groups can't be members; people can't be given members
    other = client.post("/api/people", json={"name": "Joneses", "kind": "group"}).json()
    assert (
        client.post(f"/api/people/{g['id']}/members", json={"person_id": other["id"]}).status_code
        == 400
    )
    r = client.post("/api/people", json={"name": "X", "member_ids": [nana["id"]]})
    assert r.status_code == 400

    client.post(
        "/api/gifts",
        json={"year": 2025, "event": "Christmas", "item": "Ham", "from_names": ["Smiths"]},
    )
    client.post(
        "/api/gifts",
        json={"year": 2025, "event": "Christmas", "item": "Tea", "from_names": ["Nana"]},
    )
    r = client.get("/api/gifts", params={"q": "nana"}).json()
    assert {g["item"]: g["via_groups"] for g in r["results"]} == {"Ham": ["Smiths"], "Tea": []}
    r = client.get("/api/gifts", params={"q": "smiths", "include_members": "true"}).json()
    assert sorted(x["item"] for x in r["results"]) == ["Ham", "Tea"]

    listed = {p["name"]: p for p in client.get("/api/people").json()}
    assert listed["Smiths"]["kind"] == "group"
    assert listed["Nana"]["groups"] == [{"id": g["id"], "name": "Smiths"}]

    r = client.patch(f"/api/people/{g['id']}", json={"kind": "person"})
    assert r.status_code == 200 and r.json()["kind"] == "person" and r.json()["members"] == []
    r = client.patch(f"/api/people/{g['id']}", json={"kind": "alien"})
    assert r.status_code == 422
