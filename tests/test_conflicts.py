"""Two people editing at once: version checks and duplicate warnings."""

import io
import threading

from PIL import Image

ALICE = {"X-authentik-username": "alice"}
BOB = {"X-authentik-username": "bob"}


def setup_gift(client, item="Lego castle", **kw):
    client.post("/api/people", json={"name": "Emma"})
    body = {"year": 2026, "event": "Christmas", "item": item, "to_names": ["Emma"], **kw}
    r = client.post("/api/gifts", json=body, headers=ALICE)
    assert r.status_code == 201, r.text
    return r.json()


def edit(client, g, headers, **changes):
    body = {
        "year": g["year"],
        "event": g["event"],
        "item": g["item"],
        "to_person_ids": [t["person_id"] for t in g["to"]],
        "version": g["version"],
        **changes,
    }
    return client.put(f"/api/gifts/{g['id']}", json=body, headers=headers)


def test_new_gift_starts_at_version_1(client):
    g = setup_gift(client)
    assert g["version"] == 1
    assert g["updated_by"] is None
    assert g["possible_duplicates"] == []


def test_edit_bumps_version_and_records_editor(client):
    g = setup_gift(client)
    r = edit(client, g, BOB, item="Lego castle (big)")
    assert r.status_code == 200
    assert r.json()["version"] == 2
    assert r.json()["updated_by"] == "bob"
    assert r.json()["entered_by"] == "alice"  # creator unchanged


def test_stale_edit_is_refused_with_current_version(client):
    g = setup_gift(client)  # both load version 1
    assert edit(client, g, BOB, item="Bob's edit").status_code == 200
    r = edit(client, g, ALICE, item="Alice's edit")  # still holding version 1
    assert r.status_code == 409
    body = r.json()
    assert body["conflict"] == "edit"
    assert body["detail"] == "bob changed this gift while you were editing it"
    assert body["current"]["item"] == "Bob's edit"
    assert body["current"]["version"] == 2
    # Nothing was overwritten.
    assert client.get(f"/api/gifts/{g['id']}").json()["item"] == "Bob's edit"
    # "Save mine anyway": retry with the version from the conflict.
    r = edit(client, body["current"], ALICE, item="Alice's edit")
    assert r.status_code == 200 and r.json()["version"] == 3


def test_simultaneous_edits_exactly_one_wins(client):
    g = setup_gift(client)
    codes = {}

    def go(name, headers):
        codes[name] = edit(client, g, headers, item=f"{name}'s edit").status_code

    ts = [threading.Thread(target=go, args=a) for a in (("alice", ALICE), ("bob", BOB))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes.values()) == [200, 409]
    assert client.get(f"/api/gifts/{g['id']}").json()["version"] == 2


def test_edit_without_version_still_overwrites(client):
    """Scripts that don't send a version keep the old behaviour."""
    g = setup_gift(client)
    edit(client, g, BOB, item="first")
    r = edit(client, {**g, "version": None}, ALICE, item="second")
    assert r.status_code == 200 and r.json()["item"] == "second"


def test_photo_change_bumps_version(client):
    g = setup_gift(client)
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, "PNG")
    r = client.post(
        f"/api/gifts/{g['id']}/photo",
        files={"file": ("p.png", buf.getvalue(), "image/png")},
        headers=BOB,
    )
    assert r.json()["version"] == 2 and r.json()["updated_by"] == "bob"
    assert edit(client, g, ALICE, item="x").status_code == 409
    r = client.delete(f"/api/gifts/{g['id']}/photo", headers=ALICE)
    assert r.json()["version"] == 3


def test_possible_duplicates(client):
    first = setup_gift(client, "Lego Castle")
    # Same present logged again by someone else: saved, but flagged.
    r = client.post(
        "/api/gifts",
        json={
            "year": 2026,
            "event": "Christmas",
            "item": "  lego   castle ",
            "to_names": ["Emma"],
        },
        headers=BOB,
    )
    assert r.status_code == 201
    dups = r.json()["possible_duplicates"]
    assert [d["id"] for d in dups] == [first["id"]]
    assert dups[0]["entered_by"] == "alice"
    # Different recipient, year or event: not a duplicate.
    client.post("/api/people", json={"name": "Leo"})
    for change in ({"to_names": ["Leo"]}, {"year": 2025}, {"event": "Birthday"}):
        body = {"year": 2026, "event": "Christmas", "item": "Lego castle", "to_names": ["Emma"]}
        body.update(change)
        assert client.post("/api/gifts", json=body).json()["possible_duplicates"] == []
