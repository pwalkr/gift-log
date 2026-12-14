"""Main API routes against a temporary SQLite database."""

import csv
import io
import sqlite3
from datetime import date

from PIL import Image


def mk_person(client, name, *aliases):
    r = client.post("/api/people", json={"name": name})
    assert r.status_code == 201, r.text
    p = r.json()
    for a in aliases:
        r = client.post(f"/api/people/{p['id']}/aliases", json={"alias": a})
        assert r.status_code == 201, r.text
        p = r.json()
    return p


def alias_id(person, alias):
    return next(a["id"] for a in person["aliases"] if a["alias"] == alias)


def mk_gift(client, item, from_ids=(), to_ids=(), year=2025, event="Christmas", **kw):
    body = {
        "year": year,
        "event": event,
        "item": item,
        "from_alias_ids": list(from_ids),
        "to_person_ids": list(to_ids),
        **kw,
    }
    r = client.post("/api/gifts", json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_health_and_migrations(client, settings):
    r = client.get("/api/health")
    assert r.json() == {"ok": True, "schema_version": 5}
    c = sqlite3.connect(settings.db_path)
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


def test_migrations_idempotent(settings):
    from app.main import create_app

    create_app(settings)
    create_app(settings)
    c = sqlite3.connect(settings.db_path)
    assert c.execute("SELECT count(*) FROM schema_version").fetchone()[0] == 5


def test_entered_by_from_authentik_header(client):
    nana = mk_person(client, "Nana")
    r = client.post(
        "/api/gifts",
        json={
            "year": 2025,
            "event": "Christmas",
            "item": "Lego",
            "from_alias_ids": [alias_id(nana, "Nana")],
        },
        headers={"X-authentik-username": "jane"},
    )
    assert r.status_code == 201
    assert r.json()["entered_by"] == "jane"
    assert (
        client.get("/api/meta", headers={"X-authentik-username": "jane"}).json()["user"] == "jane"
    )


def test_create_gift_full_shape(client):
    nana = mk_person(client, "Margaret", "Nana")
    emma = mk_person(client, "Emma")
    g = mk_gift(client, "  Lego castle ", [alias_id(nana, "Nana")], [emma["id"]], notes="big one")
    assert g["item"] == "Lego castle"
    assert g["from"] == [
        {
            "alias_id": alias_id(nana, "Nana"),
            "alias": "Nana",
            "person_id": nana["id"],
            "name": "Margaret",
            "kind": "person",
        }
    ]
    assert g["to"] == [{"person_id": emma["id"], "name": "Emma", "kind": "person"}]
    assert g["entered_at"] and g["updated_at"]
    assert client.get(f"/api/gifts/{g['id']}").json()["item"] == "Lego castle"


def test_create_gift_validation(client):
    r = client.post("/api/gifts", json={"year": 2025, "event": "Easter", "item": "x"})
    assert r.status_code == 422
    r = client.post("/api/gifts", json={"year": 2025, "event": "Other", "item": "   "})
    assert r.status_code == 422
    r = client.post(
        "/api/gifts", json={"year": 2025, "event": "Other", "item": "x", "from_alias_ids": [999]}
    )
    assert r.status_code == 422


def test_create_gift_by_names_for_scripts(client):
    r = client.post(
        "/api/gifts",
        json={
            "year": 2025,
            "event": "Other",
            "item": "Egg",
            "event_note": "Easter",
            "from_names": ["Aunt Bee"],
        },
    )
    assert r.status_code == 422
    assert "Aunt Bee" in r.json()["detail"]
    r = client.post(
        "/api/gifts",
        json={
            "year": 2025,
            "event": "Other",
            "item": "Egg",
            "event_note": "Easter",
            "from_names": ["Aunt Bee"],
            "to_names": ["Emma"],
            "create_missing": True,
        },
    )
    assert r.status_code == 201
    g = r.json()
    assert g["from"][0]["alias"] == "Aunt Bee"
    assert g["to"][0]["name"] == "Emma"


def test_idempotent_client_id(client):
    body = {"year": 2025, "event": "Christmas", "item": "Robot", "client_id": "abc-123"}
    r1 = client.post("/api/gifts", json=body)
    r2 = client.post("/api/gifts", json=body)
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert client.get("/api/gifts").json()["total"] == 1


def test_update_and_delete_gift(client):
    mom = mk_person(client, "Mom")
    dad = mk_person(client, "Dad")
    g = mk_gift(client, "Mug", [alias_id(mom, "Mom")])
    r = client.put(
        f"/api/gifts/{g['id']}",
        json={
            "year": 2024,
            "event": "Birthday",
            "item": "Big mug",
            "from_alias_ids": [alias_id(mom, "Mom"), alias_id(dad, "Dad")],
        },
    )
    assert r.status_code == 200
    u = r.json()
    assert (u["year"], u["event"], u["item"]) == (2024, "Birthday", "Big mug")
    assert [f["alias"] for f in u["from"]] == ["Mom", "Dad"]
    assert client.get("/api/gifts?q=big").json()["total"] == 1
    assert client.get("/api/gifts?q=mug").json()["total"] == 1
    assert client.delete(f"/api/gifts/{g['id']}").status_code == 204
    assert client.get(f"/api/gifts/{g['id']}").status_code == 404
    assert client.get("/api/gifts?q=mug").json()["total"] == 0  # FTS row removed


def test_search_routes(client):
    this_year = date.today().year
    nana = mk_person(client, "Margaret", "Nana")
    mom = mk_person(client, "Mom")
    emma = mk_person(client, "Emma")
    n, m = alias_id(nana, "Nana"), alias_id(mom, "Mom")
    mk_gift(client, "Lego castle", [n], [emma["id"]], year=this_year)
    mk_gift(client, "Dinosaur book", [m], [emma["id"]], year=this_year - 1)
    mk_gift(client, "Bike", [m], [emma["id"]], year=2024, event="Birthday")
    mk_gift(client, "Jigsaw", [alias_id(nana, "Margaret")], year=2024)
    mk_gift(client, "Chocolate egg", [m], year=this_year, event="Other", event_note="Easter")

    def items(q):
        return sorted(
            g["item"] for g in client.get("/api/gifts", params={"q": q}).json()["results"]
        )

    assert items("lego") == ["Lego castle"]
    assert items("dino") == ["Dinosaur book"]  # FTS prefix
    assert items("saur") == ["Dinosaur book"]  # substring fallback
    assert items("nana") == ["Jigsaw", "Lego castle"]  # all aliases roll up
    assert items(f"nana {this_year}") == ["Lego castle"]
    assert items("from mom last year") == ["Dinosaur book"]
    assert items("christmas 2024") == ["Jigsaw"]
    assert items("birthday") == ["Bike"]
    assert items("easter") == ["Chocolate egg"]  # event_note
    assert items("to emma bike") == ["Bike"]
    assert items("from nobody") == []
    assert len(items("")) == 5

    r = client.get("/api/gifts", params={"q": "from nana 2024"}).json()
    assert r["parsed"]["from"] == [{"text": "nana", "people": ["Margaret"]}]
    assert r["parsed"]["years"] == [2024]


def test_suggest_and_recent(client):
    nana = mk_person(client, "Margaret", "Nana")
    emma = mk_person(client, "Emma")
    mk_gift(client, "Lego", [alias_id(nana, "Nana")], [emma["id"]])
    s = client.get("/api/people/suggest", params={"q": "na"}).json()
    assert s[0]["alias"] == "Nana" and s[0]["name"] == "Margaret"
    rf = client.get("/api/people/recent", params={"side": "from"}).json()
    assert [r["alias"] for r in rf] == ["Nana"]
    rt = client.get("/api/people/recent", params={"side": "to"}).json()
    assert [r["name"] for r in rt] == ["Emma"]


def test_people_routes(client):
    nana = mk_person(client, "Nana")
    r = client.post("/api/people", json={"name": "nana"})
    assert r.status_code == 409
    assert r.json()["person"]["id"] == nana["id"]

    gm = mk_person(client, "Grandma")
    r = client.post(f"/api/people/{gm['id']}/aliases", json={"alias": "NANA"})
    assert r.status_code == 409

    r = client.patch(f"/api/people/{nana['id']}", json={"name": "Margaret", "notes": "Dad's mum"})
    assert r.status_code == 200
    assert {a["alias"] for a in r.json()["aliases"]} == {"Nana", "Margaret"}

    mk_gift(client, "Tea", [alias_id(gm, "Grandma")], [gm["id"]])
    r = client.post(f"/api/people/{nana['id']}/merge", json={"source_id": gm["id"]})
    assert r.status_code == 200
    merged = r.json()
    assert {a["alias"] for a in merged["aliases"]} == {"Nana", "Margaret", "Grandma"}
    assert merged["gifts_from"] == 1 and merged["gifts_to"] == 1
    assert client.get(f"/api/people/{gm['id']}").status_code == 404

    gma = next(a for a in merged["aliases"] if a["alias"] == "Grandma")
    assert client.delete(f"/api/aliases/{gma['id']}").status_code == 204
    g = client.get("/api/gifts?q=tea").json()["results"][0]
    assert g["from"][0]["alias"] == "Margaret"

    people = client.get("/api/people").json()
    assert [p["name"] for p in people] == ["Margaret"]
    assert client.delete(f"/api/people/{nana['id']}").status_code == 400

    lonely = mk_person(client, "Lonely")
    assert client.delete(f"/api/people/{lonely['id']}").status_code == 204


def test_export_csv(client):
    nana = mk_person(client, "Margaret", "Nana")
    emma = mk_person(client, "Emma")
    mk_gift(client, 'Lego, "big"', [alias_id(nana, "Nana")], [emma["id"]])
    r = client.get("/api/export.csv")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0]["item"] == 'Lego, "big"'
    assert rows[0]["from"] == "Nana"
    assert rows[0]["from_people"] == "Margaret"
    assert rows[0]["to"] == "Emma"


def test_photo_upload_resizes(client, settings):
    g = mk_gift(client, "Kite")
    buf = io.BytesIO()
    Image.new("RGB", (4000, 3000), "red").save(buf, "PNG")
    r = client.post(
        f"/api/gifts/{g['id']}/photo", files={"file": ("kite.png", buf.getvalue(), "image/png")}
    )
    assert r.status_code == 200, r.text
    url = r.json()["photo_url"]
    img = client.get(url)
    assert img.status_code == 200
    assert max(Image.open(io.BytesIO(img.content)).size) == settings.max_photo_px
    r = client.post(
        f"/api/gifts/{g['id']}/photo", files={"file": ("x.txt", b"not an image", "text/plain")}
    )
    assert r.status_code == 400
    name = url.rsplit("/", 1)[1]
    client.delete(f"/api/gifts/{g['id']}")
    assert not (settings.photo_dir / name).exists()


def test_photo_path_traversal(client):
    assert client.get("/photos/..%2Fgifts.db").status_code == 404


def test_app_files_must_be_revalidated(client):
    """Stale app.js/style.css after an upgrade would break the page."""
    for path in ("/", "/app.js", "/style.css", "/manifest.webmanifest", "/sw.js"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["cache-control"] == "no-cache", path
    etag = client.get("/app.js").headers["etag"]
    assert client.get("/app.js", headers={"If-None-Match": etag}).status_code == 304


def test_pages_have_their_own_urls(client):
    """/, /add, /search and /people all serve the app; other paths are 404."""
    home = client.get("/")
    for path in ("/", "/add", "/plan", "/search", "/people", "/search?q=lego"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("text/html"), path
        assert r.headers["cache-control"] == "no-cache", path
        assert r.text == home.text, path
    assert client.get("/nope").status_code == 404
    assert client.get("/api/nope").status_code == 404


def test_manifest_points_at_page_urls(client):
    m = client.get("/manifest.webmanifest").json()
    assert m["start_url"] == "/"
    assert [s["url"] for s in m["shortcuts"]] == ["/add", "/search", "/people"]
