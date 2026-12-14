"""Plan page: gift ideas, their flags, and turning them into gifts."""

import threading
from datetime import UTC, datetime, timedelta

from app import ideas as I

ALICE = {"X-authentik-username": "alice"}
XMAS = {"year": 2026, "event": "Christmas"}


def person(client, name, **kw):
    r = client.post("/api/people", json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def idea(client, person_id, item="Kite", **kw):
    r = client.post("/api/ideas", json={"person_id": person_id, "item": item, **kw}, headers=ALICE)
    assert r.status_code == 201, r.text
    return r.json()


def plan(client):
    return client.get("/api/ideas").json()


def total_gifts(client):
    return client.get("/api/gifts").json()["total"]


def test_add_for_people_and_groups(client):
    emma = person(client, "Emma")
    fam = person(client, "The Smiths", kind="group")
    person(client, "Nobody")
    idea(client, fam["id"], "Board game")
    i = idea(client, emma["id"], "  Kite ")
    idea(client, emma["id"], "Book")
    assert (i["item"], i["ordered"], i["wrapped"], i["gift"]) == ("Kite", False, False, None)
    assert i["created_by"] == "alice"
    p = plan(client)
    assert [(x["name"], x["kind"], [y["item"] for y in x["ideas"]]) for x in p] == [
        ("Emma", "person", ["Kite", "Book"]),
        ("The Smiths", "group", ["Board game"]),
    ]


def test_flags_are_independent(client):
    i = idea(client, person(client, "Emma")["id"])
    url = f"/api/ideas/{i['id']}"
    assert client.patch(url, json={"wrapped": True}).json()["ordered"] is False
    r = client.patch(url, json={"ordered": True}).json()
    assert (r["ordered"], r["wrapped"]) == (True, True)
    r = client.patch(url, json={"wrapped": False, "item": "Big kite"}).json()
    assert (r["item"], r["ordered"], r["wrapped"]) == ("Big kite", True, False)


def test_remove_and_validation(client):
    emma = person(client, "Emma")
    i = idea(client, emma["id"])
    assert client.delete(f"/api/ideas/{i['id']}").status_code == 204
    assert plan(client) == []
    assert client.delete(f"/api/ideas/{i['id']}").status_code == 404
    assert client.patch(f"/api/ideas/{i['id']}", json={"ordered": True}).status_code == 404
    assert client.post("/api/ideas", json={"person_id": 999, "item": "x"}).status_code == 404
    blank = {"person_id": emma["id"], "item": "   "}
    assert client.post("/api/ideas", json=blank).status_code == 422


def test_retry_does_not_add_twice(client):
    body = {"person_id": person(client, "Emma")["id"], "item": "Kite", "client_id": "same"}
    a, b = client.post("/api/ideas", json=body), client.post("/api/ideas", json=body)
    assert (a.status_code, b.status_code) == (201, 200)
    assert a.json()["id"] == b.json()["id"]


def test_give_adds_to_the_log_and_undo_reopens(client):
    fam = person(client, "The Smiths", kind="group")
    i = idea(client, fam["id"], "Board game", ordered=True)
    r = client.post(f"/api/ideas/{i['id']}/give", json=XMAS, headers=ALICE)
    assert r.status_code == 200, r.text
    gid = r.json()["gift_id"]
    g = client.get(f"/api/gifts/{gid}").json()
    assert (g["item"], g["year"], g["event"], g["entered_by"]) == (
        "Board game",
        2026,
        "Christmas",
        "alice",
    )
    assert [t["name"] for t in g["to"]] == ["The Smiths"] and g["from"] == []
    assert client.get("/api/activity?limit=1").json()["items"][0]["gift_id"] == gid
    given = plan(client)[0]["ideas"][0]
    assert given["gift_id"] == gid
    assert given["gift"] == {"year": 2026, "event": "Christmas", "event_note": ""}

    client.delete(f"/api/gifts/{gid}")  # Undo
    again = plan(client)[0]["ideas"][0]
    assert (again["gift_id"], again["gift"], again["ordered"]) == (None, None, True)


def test_give_twice_at_once_makes_one_gift(client):
    i = idea(client, person(client, "Emma")["id"])
    ids = []

    def go():
        ids.append(client.post(f"/api/ideas/{i['id']}/give", json=XMAS).json()["gift_id"])

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ids) == 2 and ids[0] == ids[1]
    assert total_gifts(client) == 1


def test_give_flags_a_gift_already_logged(client):
    emma = person(client, "Emma")
    client.post("/api/gifts", json={**XMAS, "item": "kite", "to_person_ids": [emma["id"]]})
    i = idea(client, emma["id"], "Kite")
    r = client.post(f"/api/ideas/{i['id']}/give", json=XMAS).json()
    assert [d["item"] for d in r["possible_duplicates"]] == ["kite"]


def test_removing_a_given_idea_keeps_the_gift(client):
    i = idea(client, person(client, "Emma")["id"])
    client.post(f"/api/ideas/{i['id']}/give", json=XMAS)
    client.delete(f"/api/ideas/{i['id']}")
    assert total_gifts(client) == 1


def test_given_ideas_drop_off_the_plan_after_a_while(client, conn):
    emma = person(client, "Emma")
    i = idea(client, emma["id"], "Kite")
    idea(client, emma["id"], "Book")
    client.post(f"/api/ideas/{i['id']}/give", json=XMAS)
    later = datetime.now(UTC) + timedelta(days=I.GIVEN_VISIBLE_DAYS + 1)
    assert [x["item"] for x in I.list_plan(conn)[0]["ideas"]] == ["Kite", "Book"]
    assert [x["item"] for x in I.list_plan(conn, later)[0]["ideas"]] == ["Book"]


def test_merge_moves_ideas_and_delete_is_refused(client):
    nana, gran = person(client, "Nana"), person(client, "Gran")
    idea(client, gran["id"], "Scarf")
    r = client.delete(f"/api/people/{gran['id']}")
    assert r.status_code == 400 and "1 gift idea" in r.json()["detail"]
    client.post(f"/api/people/{nana['id']}/merge", json={"source_id": gran["id"]})
    assert [(p["name"], p["ideas"][0]["item"]) for p in plan(client)] == [("Nana", "Scarf")]


def test_remove_person_from_plan(client):
    emma, leo = person(client, "Emma"), person(client, "Leo")
    given = idea(client, emma["id"], "Puzzle")
    client.post(f"/api/ideas/{given['id']}/give", json=XMAS)
    seen = idea(client, emma["id"], "Kite")
    idea(client, leo["id"], "Book")
    idea(client, emma["id"], "Added meanwhile")
    r = client.delete(f"/api/people/{emma['id']}/ideas", params={"through_id": seen["id"]})
    assert r.json() == {"removed": 2}
    assert [(p["name"], [i["item"] for i in p["ideas"]]) for p in plan(client)] == [
        ("Emma", ["Added meanwhile"]),
        ("Leo", ["Book"]),
    ]
    assert total_gifts(client) == 1  # the given gift stays in the log
    assert client.delete(f"/api/people/{emma['id']}/ideas").status_code == 422
