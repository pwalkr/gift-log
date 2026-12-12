"""Online backups via SQLite's backup API, plus a nightly scheduler.

Two pools, each pruned on its own so one can't push out the other:
    automatic  gifts-YYYYmmdd-HHMMSS.sqlite3         nightly + at startup (BACKUP_KEEP)
    manual     gifts-manual-YYYYmmdd-HHMMSS.sqlite3  "Back up now" / CLI (BACKUP_KEEP_MANUAL)

Photos are mirrored into BACKUP_DIR/photos/ on every backup. Photo filenames are
never reused, so files are only ever added there (a deleted or replaced photo
stays recoverable).

Run a one-off (manual) backup from the command line:
    python -m app.backup            # manual pool
    python -m app.backup --auto     # automatic pool
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .config import Settings
from .db import connect

log = logging.getLogger("giftlog.backup")
SUFFIX = ".sqlite3"
KINDS = ("auto", "manual")
_PREFIX = {"auto": "gifts-", "manual": "gifts-manual-"}
_NAME_RE = {
    "auto": re.compile(r"^gifts-\d{8}-\d{6}(-\d+)?\.sqlite3$"),
    "manual": re.compile(r"^gifts-manual-\d{8}-\d{6}(-\d+)?\.sqlite3$"),
}


def list_backups(backup_dir: Path, kind: str = "auto") -> list[Path]:
    """Backups of one kind, oldest first."""
    if not backup_dir.is_dir():
        return []
    files = [p for p in backup_dir.iterdir() if _NAME_RE[kind].match(p.name)]
    return sorted(files, key=lambda p: (p.stat().st_mtime, p.name))


def describe(backup_dir: Path) -> dict:
    """Summary for the API/UI: newest first, per kind."""
    out: dict = {}
    for kind in KINDS:
        files = list_backups(backup_dir, kind)
        out[kind] = [
            {
                "name": p.name,
                "created": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                "bytes": p.stat().st_size,
            }
            for p in reversed(files)
        ]
    return out


def _dest(backup_dir: Path, kind: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{_PREFIX[kind]}{stamp}{SUFFIX}"
    n = 2
    while dest.exists():  # two backups in the same second
        dest = backup_dir / f"{_PREFIX[kind]}{stamp}-{n}{SUFFIX}"
        n += 1
    return dest


def mirror_photos(settings: Settings) -> int:
    """Copy photos not yet in BACKUP_DIR/photos/. Returns how many were copied."""
    if not settings.photo_dir.is_dir():
        return 0
    target = settings.backup_dir / "photos"
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for src in settings.photo_dir.iterdir():
        if src.is_file() and not src.name.endswith(".partial") and not (target / src.name).exists():
            tmp = target / (src.name + ".partial")
            shutil.copy2(src, tmp)
            tmp.replace(target / src.name)
            copied += 1
    return copied


def backup_now(settings: Settings, kind: str = "manual") -> Path:
    """Copy the live DB into the given pool, mirror photos, and prune that pool."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    dest = _dest(settings.backup_dir, kind)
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
    photos = mirror_photos(settings)
    keep = settings.backup_keep if kind == "auto" else settings.backup_keep_manual
    prune(settings.backup_dir, keep, kind)
    log.info("%s backup written: %s (+%d new photos)", kind, dest, photos)
    return dest


def prune(backup_dir: Path, keep: int, kind: str = "auto") -> None:
    files = list_backups(backup_dir, kind)
    for old in files[: max(0, len(files) - keep)]:
        old.unlink(missing_ok=True)


def _next_run(hhmm: str, now: datetime) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    run = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


async def scheduler(settings: Settings) -> None:
    """Automatic backup at startup if the newest one is >24h old, then nightly."""
    if settings.backup_time.lower() in ("off", "", "none", "disabled"):
        log.info("nightly backups disabled")
        return
    try:
        newest = list_backups(settings.backup_dir, "auto")
        if not newest or (
            datetime.now() - datetime.fromtimestamp(newest[-1].stat().st_mtime)
        ) > timedelta(hours=24):
            await asyncio.to_thread(backup_now, settings, "auto")
    except Exception:
        log.exception("startup backup failed")
    while True:
        wait = (_next_run(settings.backup_time, datetime.now()) - datetime.now()).total_seconds()
        await asyncio.sleep(max(wait, 1))
        try:
            await asyncio.to_thread(backup_now, settings, "auto")
        except Exception:
            log.exception("nightly backup failed")


def main(argv: list[str] | None = None) -> Path:
    ap = argparse.ArgumentParser(description="Write one backup now.")
    ap.add_argument("--auto", action="store_true", help="use the automatic pool")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    path = backup_now(Settings.from_env(), "auto" if args.auto else "manual")
    print(path)
    return path


if __name__ == "__main__":
    main()
