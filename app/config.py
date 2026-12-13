"""Configuration, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    db_path: Path
    photo_dir: Path
    backup_dir: Path
    backup_keep: int = 30  # automatic (nightly/startup) backups kept
    backup_keep_manual: int = 30  # "Back up now" backups kept, in their own pool
    # "HH:MM" in the container's local time (set TZ), or "off" to disable.
    backup_time: str = "03:30"
    # Header in which the sign-in proxy (Authentik, oauth2-proxy, Authelia, ...)
    # passes the signed-in user. The default suits Authentik.
    user_header: str = "X-authentik-username"
    max_photo_px: int = 1600

    @classmethod
    def from_env(cls) -> Settings:
        db_path = Path(os.environ.get("DB_PATH", "./data/gifts.db")).resolve()
        base = db_path.parent
        return cls(
            db_path=db_path,
            photo_dir=Path(os.environ.get("PHOTO_DIR", base / "photos")).resolve(),
            backup_dir=Path(os.environ.get("BACKUP_DIR", base / "backups")).resolve(),
            backup_keep=int(os.environ.get("BACKUP_KEEP", "30")),
            backup_keep_manual=int(os.environ.get("BACKUP_KEEP_MANUAL", "30")),
            backup_time=os.environ.get("BACKUP_TIME", "03:30").strip(),
            user_header=os.environ.get("USER_HEADER", "X-authentik-username"),
            max_photo_px=int(os.environ.get("MAX_PHOTO_PX", "1600")),
        )

    def ensure_dirs(self) -> None:
        for d in (self.db_path.parent, self.photo_dir, self.backup_dir):
            d.mkdir(parents=True, exist_ok=True)
