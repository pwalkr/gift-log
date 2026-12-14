"""Activity log: backfill, what gets recorded, and the API."""

import io
import json
import shutil

from PIL import Image

from app import db

ALICE = {"X-authentik-username": "alice"}
BOB = {"X-authentik-username": "bob"}


def acts(client, **params):
    return client.get("/api/activity", params=params).json()


def latest(client):
    return acts(client, limit=1)["items"][0]


def mk_gift(client, item="Kite", headers=ALICE, **kw):
    body = {"year": 2026, "event": "Christmas", "item": item, "create_missing": True, **kw}
    r = client.post("/api/gifts", json=body, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def put(client, g, headers=BOB, **changes):
    body = {
        "year": g["year"],
        "event": g["event"],
        "item": g["item"],
        "from_alias_ids": [f["alias_id"] for f in g["from"]],
        "to_person_ids": [t["person_id"] for t in g["to"]],
        **changes,
    }
    r = client.put(f"/api/gifts/{g['id']}", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------ backfill


def test_migration_backfills_existing_gifts(tmp_path):
    """Gifts that existed before 004 get an "add" entry; edited ones an "edit"."""
    old = tmp_path / "old"
    old.mkdir()
    for f in ("001_initial.sql", "002_groups.sql", "003_gift_versions.sql"):
        shutil.copy(db.MIGRATIONS_DIR / f, old)
    conn = db.connect(tmp_path / "g.db")
    db.migrate(conn, old)
    conn.execute("INSERT INTO people (name) VALUES ('Nana'), ('Emma')")
    for item, at, version in (
        ("Kite", "2025-12-25T10:00:00Z", 1),
        ("Bike", "2026-01-02T09:00:00Z", 3),
    ):
        gid = conn.execute(
            """INSERT INTO gifts (year, event, item, entered_by, entered_at, updated_at,
                                  updated_by, version)
               VALUES (2025, 'Christmas', ?, 'alice', ?, '2026-02-01T00:00:00Z', 'bob', ?)""",
            (item, at, version),
        ).lastrowid
        conn.execute(
            """INSERT INTO gift_from (gift_id, alias_id)
               SELECT ?, id FROM aliases WHERE alias = 'Nana'""",
            (gid,),
        )
        conn.execute(
            "INSERT INTO gift_to (gift_id, person_id) SELECT ?, id FROM people WHERE name='Emma'",
            (gid,),
        )
    assert db.migrate(conn) == [4, 5]
    rows = [dict(r) for r in conn.execute("SELECT * FROM activity ORDER BY id")]
    assert [(r["action"], json.loads(r["data"])["gift"]["item"]) for r in rows] == [
        ("add", "Kite"),
        ("add", "Bike"),
        ("edit", "Bike"),  # version 3, updated later: ordered by time
    ]
    first = json.loads(rows[0]["data"])
    assert first["gift"]["from"] == ["Nana"] and first["gift"]["to"] == ["Emma"]
    assert first["backfilled"] is True
    assert rows[0]["user"] == "alice" and rows[2]["user"] == "bob"


# ------------------------------------------------------------ gifts


def test_add_edit_delete_are_recorded(client):
    g = mk_gift(client, "Kite", from_names=["Nana"], to_names=["Emma"])
    a = latest(client)
    assert (a["entity"], a["action"], a["user"], a["gift_id"]) == ("gift", "add", "alice", g["id"])
    assert a["data"]["gift"] == {
        "item": "Kite",
        "year": 2026,
        "event": "Christmas",
        "event_note": "",
        "notes": "",
        "from": ["Nana"],
        "to": ["Emma"],
    }
    assert a["exists"] is True

    client.post("/api/people", json={"name": "Leo"})
    leo = next(p for p in client.get("/api/people").json() if p["name"] == "Leo")
    g2 = put(client, g, item="Big kite", to_person_ids=[leo["id"]])
    e = latest(client)
    assert (e["action"], e["user"]) == ("edit", "bob")
    assert e["data"]["changes"] == [
        {"field": "item", "from": "Kite", "to": "Big kite"},
        {"field": "to", "added": ["Leo"], "removed": ["Emma"]},
    ]
    assert e["data"]["gift"]["item"] == "Big kite"

    n = len(acts(client)["items"])
    put(client, g2)  # saved without changes: not worth an entry
    assert len(acts(client)["items"]) == n

    assert client.delete(f"/api/gifts/{g['id']}", headers=ALICE).status_code == 204
    d = latest(client)
    assert (d["action"], d["user"]) == ("delete", "alice")
    assert d["data"]["gift"]["item"] == "Big kite"  # still described after it's gone
    assert d["exists"] is False
    assert all(x["exists"] is False for x in acts(client)["items"] if x["gift_id"] == g["id"])


def test_photo_changes_are_recorded(client):
    g = mk_gift(client)
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, "PNG")
    client.post(
        f"/api/gifts/{g['id']}/photo",
        files={"file": ("p.png", buf.getvalue(), "image/png")},
        headers=BOB,
    )
    assert (latest(client)["action"], latest(client)["user"]) == ("photo_add", "bob")
    client.delete(f"/api/gifts/{g['id']}/photo", headers=ALICE)
    assert latest(client)["action"] == "photo_remove"


def test_idempotent_replay_is_not_recorded_twice(client):
    body = {"year": 2026, "event": "Christmas", "item": "Robot", "client_id": "same"}
    client.post("/api/gifts", json=body)
    client.post("/api/gifts", json=body)
    assert [a["action"] for a in acts(client)["items"]] == ["add"]


# ------------------------------------------------------------ people


def test_people_changes_are_recorded(client):
    def person(name, **kw):
        return client.post("/api/people", json={"name": name, **kw}, headers=ALICE).json()

    nana = person("Nana")
    assert (latest(client)["entity"], latest(client)["action"]) == ("person", "add")

    client.patch(f"/api/people/{nana['id']}", json={"name": "Margaret"}, headers=BOB)
    r = latest(client)
    assert (r["action"], r["user"], r["data"]["old"], r["data"]["person"]["name"]) == (
        "rename",
        "bob",
        "Nana",
        "Margaret",
    )

    client.post(f"/api/people/{nana['id']}/aliases", json={"alias": "Gran"})
    assert (latest(client)["action"], latest(client)["data"]["alias"]) == ("alias_add", "Gran")
    n = len(acts(client)["items"])
    client.post(f"/api/people/{nana['id']}/aliases", json={"alias": "gran"})  # already hers
    assert len(acts(client)["items"]) == n
    gran = next(
        a for a in client.get(f"/api/people/{nana['id']}").json()["aliases"] if a["alias"] == "Gran"
    )
    client.delete(f"/api/aliases/{gran['id']}")
    assert (latest(client)["action"], latest(client)["data"]["alias"]) == ("alias_remove", "Gran")

    fam = person("The Smiths", kind="group")
    client.post(f"/api/people/{fam['id']}/members", json={"person_id": nana["id"]})
    m = latest(client)
    assert (m["action"], m["person_id"], m["data"]["member"]) == (
        "member_add",
        fam["id"],
        "Margaret",
    )
    client.delete(f"/api/people/{fam['id']}/members/{nana['id']}")
    assert latest(client)["action"] == "member_remove"

    client.patch(f"/api/people/{fam['id']}", json={"kind": "person"})
    k = latest(client)
    assert (k["action"], k["data"]["old"], k["data"]["person"]["kind"]) == (
        "kind",
        "group",
        "person",
    )

    dup = person("Granny")
    client.post(f"/api/people/{nana['id']}/merge", json={"source_id": dup["id"]})
    mg = latest(client)
    assert (mg["action"], mg["person_id"], mg["data"]["source"]["name"]) == (
        "merge",
        nana["id"],
        "Granny",
    )

    lonely = person("Lonely")
    client.delete(f"/api/people/{lonely['id']}")
    dl = latest(client)
    assert (dl["action"], dl["data"]["person"]["name"], dl["exists"]) == ("delete", "Lonely", False)


# ------------------------------------------------------------ API


def test_paging_newest_first(client):
    for i in range(5):
        mk_gift(client, f"Gift {i}")
    page1 = acts(client, limit=2)
    assert [a["data"]["gift"]["item"] for a in page1["items"]] == ["Gift 4", "Gift 3"]
    assert page1["more"] is True
    page2 = acts(client, limit=2, before=page1["next_before"])
    assert [a["data"]["gift"]["item"] for a in page2["items"]] == ["Gift 2", "Gift 1"]
    page3 = acts(client, limit=2, before=page2["next_before"])
    assert [a["data"]["gift"]["item"] for a in page3["items"]] == ["Gift 0"]
    assert page3["more"] is False and page3["next_before"] is None


def test_activity_page_is_served(client):
    r = client.get("/activity")
    assert r.status_code == 200 and r.text == client.get("/").text
