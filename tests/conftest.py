import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402
from app.config import Settings  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "gifts.db",
        photo_dir=tmp_path / "photos",
        backup_dir=tmp_path / "backups",
        backup_keep=3,
        backup_keep_manual=2,
        backup_time="off",
    )


@pytest.fixture
def conn(settings):
    settings.ensure_dirs()
    c = db.connect(settings.db_path)
    db.migrate(c)
    yield c
    c.close()


@pytest.fixture
def client(settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(settings)) as c:
        yield c
