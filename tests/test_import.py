import builtins

from app import db
from app.search import search
from scripts.import_csv import guess_columns, main, parse_event, parse_year, split_names

CSV = """Year,Occasion,Gift,Given by,Recipient,Notes
2024,Christmas,Lego castle,Nana,Emma,
2024,Xmas,Scarf,nana,Emma & Leo,red
2025,Birthday,Bike,Mom and Dad,Emma,
2025,Easter,Chocolate egg,Grandma Smith,Leo,
,,,,,
2023,bday,Kite,Grandma,Leo,
"""


def test_helpers():
    assert parse_year("12/25/2024") == 2024
    assert parse_year("2023") == 2023
    assert parse_year("") is None
    assert parse_event("Xmas 2024") == ("Christmas", "")
    assert parse_event("Easter") == ("Other", "Easter")
    assert split_names("Mom and Dad", r"\s*(?:,|&|\band\b)\s*") == ["Mom", "Dad"]
    cols = guess_columns(["Year", "Occasion", "Gift", "Given by", "Recipient", "Notes"], {})
    assert cols == {
        "year": "Year",
        "event": "Occasion",
        "item": "Gift",
        "from": "Given by",
        "to": "Recipient",
        "notes": "Notes",
    }


def test_import_with_merge_prompts(tmp_path, monkeypatch):
    path = tmp_path / "gifts.csv"
    path.write_text(CSV)
    dbp = tmp_path / "g.db"
    # Answers: Grandma == Grandma Smith? y ; show as [2] Grandma Smith ; write? y
    answers = iter(["y", "2", "y"])
    monkeypatch.setattr(builtins, "input", lambda _p="": next(answers))
    assert main([str(path), "--db", str(dbp)]) == 0

    conn = db.connect(dbp)
    people = {r[0] for r in conn.execute("SELECT name FROM people")}
    assert people == {"Nana", "Emma", "Leo", "Mom", "Dad", "Grandma Smith"}
    gs = conn.execute("SELECT id FROM people WHERE name = 'Grandma Smith'").fetchone()[0]
    aliases = {r[0] for r in conn.execute("SELECT alias FROM aliases WHERE person_id = ?", (gs,))}
    assert aliases == {"Grandma Smith", "Grandma"}
    assert search(conn, "from grandma smith")["total"] == 2
    assert search(conn, "easter")["results"][0]["event"] == "Other"
    scarf = search(conn, "scarf")["results"][0]
    assert [t["name"] for t in scarf["to"]] == ["Emma", "Leo"]
    assert scarf["from"][0]["alias"] == "Nana"

    # Re-running imports nothing new.
    monkeypatch.setattr(builtins, "input", lambda _p="": "n")
    assert main([str(path), "--db", str(dbp), "--no-merge-prompts"]) == 0
    assert conn.execute("SELECT count(*) FROM gifts").fetchone()[0] == 5


def test_dry_run_writes_nothing(tmp_path):
    path = tmp_path / "gifts.csv"
    path.write_text(CSV)
    dbp = tmp_path / "g.db"
    assert main([str(path), "--db", str(dbp), "--dry-run", "--no-merge-prompts"]) == 0
    conn = db.connect(dbp)
    assert conn.execute("SELECT count(*) FROM gifts").fetchone()[0] == 0
