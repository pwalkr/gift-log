"""Online backups via SQLite's backup API, plus a nightly scheduler.

Run a one-off backup from the command line:
    python -m app.backup
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .config import Settings
from .db import connect

log = logging.getLogger("giftlog.backup")
PREFIX = "gifts-"
SUFFIX = ".sqlite3"


def list_backups(backup_dir: Path) -> list[Path]:
    return sorted(backup_dir.glob(f"{PREFIX}*{SUFFIX}"))


def backup_now(settings: Settings) -> Path:
    """Copy the live DB to BACKUP_DIR/gifts-YYYYmmdd-HHMMSS.sqlite3 and prune."""
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = settings.backup_dir / f"{PREFIX}{stamp}{SUFFIX}"
    tmp = dest.with_name(dest.name + ".partial")
    src = connect(settings.db_path)
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
            # Make the copy a self-contained single file.
            dst.execute("PRAGMA journal_mode = DELETE")
        finally:
            dst.close()
    finally:
        src.close()
    tmp.replace(dest)
    prune(settings.backup_dir, settings.backup_keep)
    log.info("backup written: %s", dest)
    return dest


def prune(backup_dir: Path, keep: int) -> None:
    files = list_backups(backup_dir)
    for old in files[: max(0, len(files) - keep)]:
        old.unlink(missing_ok=True)


def _next_run(hhmm: str, now: datetime) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    run = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


async def scheduler(settings: Settings) -> None:
    """Back up once at startup if the newest backup is >24h old, then nightly."""
    if settings.backup_time.lower() in ("off", "", "none", "disabled"):
        log.info("nightly backups disabled")
        return
    try:
        newest = list_backups(settings.backup_dir)
        if not newest or (
            datetime.now() - datetime.fromtimestamp(newest[-1].stat().st_mtime)
        ) > timedelta(hours=24):
            await asyncio.to_thread(backup_now, settings)
    except Exception:
        log.exception("startup backup failed")
    while True:
        wait = (_next_run(settings.backup_time, datetime.now()) - datetime.now()).total_seconds()
        await asyncio.sleep(max(wait, 1))
        try:
            await asyncio.to_thread(backup_now, settings)
        except Exception:
            log.exception("nightly backup failed")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(backup_now(Settings.from_env()))
