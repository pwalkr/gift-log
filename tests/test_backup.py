"""Backups: separate automatic/manual pools, photo mirroring, API."""

import io
import sqlite3

from PIL import Image

from app import backup as B


def _gift(conn, item):
    conn.execute(
        """INSERT INTO gifts (year, event, item, entered_at, updated_at)
           VALUES (2026, 'Christmas', ?, 'now', 'now')""",
        (item,),
    )


def test_pools_are_pruned_separately(settings, conn):
    _gift(conn, "Yo-yo")
    for _ in range(5):
        B.backup_now(settings, "auto")
    for _ in range(5):
        B.backup_now(settings, "manual")
    auto = B.list_backups(settings.backup_dir, "auto")
    manual = B.list_backups(settings.backup_dir, "manual")
    assert len(auto) == settings.backup_keep == 3
    assert len(manual) == settings.backup_keep_manual == 2
    # Lots of manual backups never push out automatic ones.
    for _ in range(10):
        B.backup_now(settings, "manual")
    assert len(B.list_backups(settings.backup_dir, "auto")) == 3
    # Same-second backups get unique names instead of overwriting.
    assert len({p.name for p in auto}) == 3


def test_backup_is_a_consistent_standalone_copy(settings, conn):
    _gift(conn, "Kite")
    path = B.backup_now(settings, "manual")
    c = sqlite3.connect(path)
    assert c.execute("SELECT item FROM gifts").fetchone()[0] == "Kite"
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()


def test_old_style_names_count_as_auto(settings, conn):
    """Backups written before the split (gifts-YYYYmmdd-HHMMSS) stay in the auto pool."""
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    (settings.backup_dir / "gifts-20261201-033000.sqlite3").write_bytes(b"")
    (settings.backup_dir / "notes.txt").write_text("not a backup")
    assert [p.name for p in B.list_backups(settings.backup_dir, "auto")] == [
        "gifts-20261201-033000.sqlite3"
    ]
    assert B.list_backups(settings.backup_dir, "manual") == []


def test_photos_are_mirrored_and_never_removed(settings, conn):
    settings.photo_dir.mkdir(parents=True, exist_ok=True)
    (settings.photo_dir / "1-aaaaaaaa.jpg").write_bytes(b"one")
    B.backup_now(settings, "manual")
    mirrored = settings.backup_dir / "photos" / "1-aaaaaaaa.jpg"
    assert mirrored.read_bytes() == b"one"
    (settings.photo_dir / "1-aaaaaaaa.jpg").unlink()  # photo deleted in the app
    (settings.photo_dir / "2-bbbbbbbb.jpg").write_bytes(b"two")
    B.backup_now(settings, "auto")
    assert mirrored.exists()  # still recoverable
    assert (settings.backup_dir / "photos" / "2-bbbbbbbb.jpg").exists()


def test_backup_api(client, settings):
    client.post("/api/gifts", json={"year": 2026, "event": "Christmas", "item": "Kite"})
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, "PNG")
    gid = client.get("/api/gifts").json()["results"][0]["id"]
    client.post(f"/api/gifts/{gid}/photo", files={"file": ("p.png", buf.getvalue(), "image/png")})

    r = client.post("/api/backup")
    assert r.status_code == 200
    body = r.json()
    assert body["backup"].startswith("gifts-manual-")
    assert body["manual"][0]["name"] == body["backup"]
    assert body["auto"] == []
    assert len(list((settings.backup_dir / "photos").iterdir())) == 1

    listed = client.get("/api/backups").json()
    assert [b["name"] for b in listed["manual"]] == [body["backup"]]
    assert {"name", "created", "bytes"} <= set(listed["manual"][0])


def test_cli_defaults_to_manual(settings, conn, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(settings.db_path))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    assert B.main([]).name.startswith("gifts-manual-")
    assert B.main(["--auto"]).name.startswith("gifts-2")
