"""Gift Log: FastAPI app serving the JSON API and the PWA frontend."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
import secrets
import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import activity, db
from . import backup as backup_mod
from . import gifts as gifts_mod
from . import ideas as ideas_mod
from . import people as people_mod
from . import search as search_mod
from .config import Settings

log = logging.getLogger("giftlog")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class AppFiles(StaticFiles):
    """Static files that browsers must revalidate before reusing.

    Without a Cache-Control header browsers cache heuristically, so after an
    upgrade a phone could pair the new index.html with an old app.js/style.css.
    `no-cache` still allows caching; an unchanged file costs one 304 request.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response


PHOTO_NAME_RE = re.compile(r"^[0-9]+-[0-9a-f]{8}\.jpg$")


# ------------------------------------------------------------------ models


class GiftIn(BaseModel):
    year: int = Field(ge=1900, le=2200)
    event: Literal["Birthday", "Christmas", "Other"]
    event_note: str = Field("", max_length=200)
    item: str = Field(min_length=1, max_length=500)
    notes: str = Field("", max_length=5000)
    from_alias_ids: list[int] = []
    from_names: list[str] = []
    to_person_ids: list[int] = []
    to_names: list[str] = []
    # When true, unknown names in from_names/to_names create new people
    # (handy for scripts); otherwise they are a 422.
    create_missing: bool = False
    # Idempotency key: re-POSTing the same client_id returns the existing gift.
    client_id: str | None = Field(None, max_length=64)
    # PUT only: the `version` you loaded. If the gift changed since, the update
    # is refused with 409 and the current gift. Omit it to overwrite regardless.
    version: int | None = None

    @field_validator("item")
    @classmethod
    def _item_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("item is required")
        return v

    @field_validator("event_note", "notes")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    notes: str = ""
    kind: Literal["person", "group"] = "person"
    # Only for groups: initial members (people, not groups).
    member_ids: list[int] = []


class PersonPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    notes: str | None = None
    # Convert person <-> group. Becoming a group removes the person from their
    # groups; becoming a person clears the member list. Gifts are unchanged.
    kind: Literal["person", "group"] | None = None


class MemberIn(BaseModel):
    person_id: int


class AliasIn(BaseModel):
    alias: str = Field(min_length=1, max_length=200)


class MergeIn(BaseModel):
    source_id: int


class IdeaIn(BaseModel):
    person_id: int  # a person or a group
    item: str = Field(min_length=1, max_length=500, pattern=r"\S")
    ordered: bool = False
    wrapped: bool = False
    # Idempotency key: re-POSTing the same client_id returns the existing idea.
    client_id: str | None = Field(None, max_length=64)


class IdeaPatch(BaseModel):
    item: str | None = Field(None, min_length=1, max_length=500, pattern=r"\S")
    ordered: bool | None = None
    wrapped: bool | None = None


class GiveIn(BaseModel):
    """The occasion an idea was given for."""

    year: int = Field(ge=1900, le=2200)
    event: Literal["Birthday", "Christmas", "Other"]
    event_note: str = Field("", max_length=200)


# ------------------------------------------------------------------ app


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    conn = db.connect(settings.db_path)
    try:
        applied = db.migrate(conn)
        if applied:
            log.info("applied migrations: %s", applied)
    finally:
        conn.close()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(backup_mod.scheduler(settings))
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Gift Log", version="1.0", lifespan=lifespan)
    app.state.settings = settings

    def get_conn() -> Iterator[sqlite3.Connection]:
        c = db.connect(settings.db_path)
        try:
            yield c
        finally:
            c.close()

    def current_user(request: Request) -> str | None:
        v = request.headers.get(settings.user_header)
        return v.strip() or None if v else None

    # ---------------------------------------------------------- errors

    @app.exception_handler(people_mod.NotFound)
    async def _nf(_req, exc):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(gifts_mod.EditConflict)
    async def _edit_conflict(_req, exc):
        return JSONResponse(
            {"detail": str(exc), "conflict": "edit", "current": exc.current}, status_code=409
        )

    @app.exception_handler(people_mod.Conflict)
    async def _conflict(_req, exc):
        return JSONResponse({"detail": str(exc), "person": exc.person}, status_code=409)

    @app.exception_handler(ValueError)
    async def _bad(_req, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(sqlite3.IntegrityError)
    async def _integrity(_req, exc):
        return JSONResponse({"detail": f"Conflicts with existing data: {exc}"}, status_code=409)

    # ---------------------------------------------------------- meta

    @app.get("/api/health")
    def health(conn=Depends(get_conn)):
        version = conn.execute("SELECT max(version) FROM schema_version").fetchone()[0]
        return {"ok": True, "schema_version": version}

    @app.get("/api/meta")
    def meta(request: Request, conn=Depends(get_conn)):
        last = conn.execute(
            "SELECT event FROM gifts ORDER BY entered_at DESC, id DESC LIMIT 1"
        ).fetchone()
        notes = [
            r[0]
            for r in conn.execute(
                """SELECT event_note FROM gifts WHERE event_note != ''
                GROUP BY event_note COLLATE NOCASE ORDER BY count(*) DESC LIMIT 20"""
            )
        ]
        return {
            "user": current_user(request),
            "today": date.today().isoformat(),
            "events": list(gifts_mod.EVENTS),
            "last_event": last[0] if last else None,
            "event_notes": notes,
        }

    # ---------------------------------------------------------- people

    @app.get("/api/people")
    def list_people(conn=Depends(get_conn)):
        return people_mod.list_people(conn)

    @app.get("/api/people/suggest")
    def suggest(q: str = "", limit: int = Query(8, ge=1, le=50), conn=Depends(get_conn)):
        return people_mod.suggest(conn, q, limit)

    @app.get("/api/people/recent")
    def recent(
        side: Literal["from", "to"] = "from",
        limit: int = Query(8, ge=1, le=30),
        conn=Depends(get_conn),
    ):
        return people_mod.recent(conn, side, limit)

    # People changes are logged here (gift changes are logged in gifts.py).
    def person_snap(conn, pid: int) -> dict:
        return activity.person_snapshot(people_mod.get_person(conn, pid))

    def log_person(conn, request, action, pid, **extra) -> None:
        data = {"person": person_snap(conn, pid), **extra}
        activity.log(conn, current_user(request), "person", action, person_id=pid, data=data)

    @app.post("/api/people", status_code=201)
    def create_person(body: PersonIn, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            pid = people_mod.create_person(conn, body.name, body.notes, body.kind, body.member_ids)
            log_person(conn, request, "add", pid)
        return people_mod.get_person(conn, pid)

    @app.get("/api/people/{person_id}")
    def get_person(person_id: int, conn=Depends(get_conn)):
        return people_mod.get_person(conn, person_id)

    @app.patch("/api/people/{person_id}")
    def patch_person(person_id: int, body: PersonPatch, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            before = people_mod.get_person(conn, person_id)
            people_mod.update_person(conn, person_id, body.name, body.notes, body.kind)
            after = people_mod.get_person(conn, person_id)
            if after["name"] != before["name"]:
                log_person(conn, request, "rename", person_id, old=before["name"])
            if after["kind"] != before["kind"]:
                log_person(conn, request, "kind", person_id, old=before["kind"])
            if after["notes"] != before["notes"]:
                log_person(conn, request, "notes", person_id)
        return people_mod.get_person(conn, person_id)

    @app.post("/api/people/{group_id}/members", status_code=201)
    def add_member(group_id: int, body: MemberIn, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            was = {m["id"] for m in people_mod.get_person(conn, group_id)["members"]}
            people_mod.add_member(conn, group_id, body.person_id)
            if body.person_id not in was:
                member = people_mod.get_person(conn, body.person_id)["name"]
                log_person(conn, request, "member_add", group_id, member=member)
        return people_mod.get_person(conn, group_id)

    @app.delete("/api/people/{group_id}/members/{person_id}")
    def remove_member(group_id: int, person_id: int, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            was = {m["id"]: m["name"] for m in people_mod.get_person(conn, group_id)["members"]}
            people_mod.remove_member(conn, group_id, person_id)
            if person_id in was:
                log_person(conn, request, "member_remove", group_id, member=was[person_id])
        return people_mod.get_person(conn, group_id)

    @app.delete("/api/people/{person_id}", status_code=204)
    def delete_person(person_id: int, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            snap = person_snap(conn, person_id)
            people_mod.delete_person(conn, person_id)
            activity.log(
                conn,
                current_user(request),
                "person",
                "delete",
                person_id=person_id,
                data={"person": snap},
            )

    @app.post("/api/people/{person_id}/aliases", status_code=201)
    def add_alias(person_id: int, body: AliasIn, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            had = people_mod.find_alias(conn, body.alias)
            people_mod.add_alias(conn, person_id, body.alias)
            if not had:
                alias = people_mod.clean_name(body.alias)
                log_person(conn, request, "alias_add", person_id, alias=alias)
        return people_mod.get_person(conn, person_id)

    @app.delete("/api/aliases/{alias_id}", status_code=204)
    def delete_alias(alias_id: int, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            row = conn.execute(
                "SELECT alias, person_id FROM aliases WHERE id = ?", (alias_id,)
            ).fetchone()
            people_mod.delete_alias(conn, alias_id)
            log_person(conn, request, "alias_remove", row["person_id"], alias=row["alias"])

    @app.post("/api/people/{person_id}/merge")
    def merge(person_id: int, body: MergeIn, request: Request, conn=Depends(get_conn)):
        """Merge person `source_id` into `person_id`."""
        with db.transaction(conn):
            source = person_snap(conn, body.source_id)
            people_mod.merge_people(conn, person_id, body.source_id)
            log_person(conn, request, "merge", person_id, source=source, source_id=body.source_id)
        return people_mod.get_person(conn, person_id)

    # ---------------------------------------------------------- gifts

    @app.get("/api/gifts")
    def search(
        q: str = "",
        limit: int = Query(100, ge=1, le=1000),
        include_members: bool = False,
        conn=Depends(get_conn),
    ):
        """Search gifts. A person also matches their groups' gifts (see `via_groups`);
        a group matches its members' own gifts only with include_members=true."""
        return search_mod.search(conn, q, limit, include_members=include_members)

    @app.get("/api/gifts/{gift_id}")
    def get_gift(gift_id: int, conn=Depends(get_conn)):
        return gifts_mod.get_gift(conn, gift_id)

    @app.post("/api/gifts", status_code=201)
    def create_gift(body: GiftIn, request: Request, response: Response, conn=Depends(get_conn)):
        existing = gifts_mod.find_by_client_id(conn, body.client_id)
        if existing is None:
            try:
                with db.transaction(conn):
                    existing = gifts_mod.find_by_client_id(conn, body.client_id)
                    if existing is None:
                        gift_id = gifts_mod.create_gift(
                            conn, body.model_dump(), current_user(request)
                        )
                        gift = gifts_mod.get_gift(conn, gift_id)
                        # Saved regardless; the client may warn and offer Undo.
                        gift["possible_duplicates"] = gifts_mod.possible_duplicates(conn, gift_id)
                        return gift
            except people_mod.NotFound as e:
                raise HTTPException(422, str(e)) from e
        response.status_code = 200  # idempotent replay
        return gifts_mod.get_gift(conn, existing)

    @app.put("/api/gifts/{gift_id}")
    def update_gift(gift_id: int, body: GiftIn, request: Request, conn=Depends(get_conn)):
        gifts_mod.get_gift(conn, gift_id)  # 404 if missing
        try:
            with db.transaction(conn):
                gifts_mod.update_gift(
                    conn, gift_id, body.model_dump(), current_user(request), body.version
                )
        except people_mod.NotFound as e:
            raise HTTPException(422, str(e)) from e
        return gifts_mod.get_gift(conn, gift_id)

    @app.delete("/api/gifts/{gift_id}", status_code=204)
    def delete_gift(gift_id: int, request: Request, conn=Depends(get_conn)):
        with db.transaction(conn):
            photo = gifts_mod.delete_gift(conn, gift_id, current_user(request))
        _remove_photo(photo)

    # ---------------------------------------------------------- photos

    def _remove_photo(name: str | None) -> None:
        if name and PHOTO_NAME_RE.match(name):
            (settings.photo_dir / name).unlink(missing_ok=True)

    @app.post("/api/gifts/{gift_id}/photo")
    def upload_photo(
        gift_id: int, request: Request, file: UploadFile = File(...), conn=Depends(get_conn)
    ):
        from PIL import Image, ImageOps, UnidentifiedImageError

        old = gifts_mod.get_gift(conn, gift_id)["photo_path"]
        raw = file.file.read(25 * 1024 * 1024 + 1)
        if len(raw) > 25 * 1024 * 1024:
            raise HTTPException(413, "Photo is too large (max 25 MB)")
        try:
            img = Image.open(io.BytesIO(raw))
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGB")
        except (UnidentifiedImageError, OSError) as e:
            raise HTTPException(400, "That file isn't an image I can read") from e
        img.thumbnail((settings.max_photo_px, settings.max_photo_px))
        name = f"{gift_id}-{secrets.token_hex(4)}.jpg"
        tmp = settings.photo_dir / (name + ".partial")
        img.save(tmp, "JPEG", quality=82, optimize=True)
        tmp.replace(settings.photo_dir / name)
        with db.transaction(conn):
            conn.execute("UPDATE gifts SET photo_path = ? WHERE id = ?", (name, gift_id))
            gifts_mod.touch(conn, gift_id, current_user(request))
            gifts_mod.log_photo(conn, gift_id, current_user(request), added=True)
        _remove_photo(old)
        return gifts_mod.get_gift(conn, gift_id)

    @app.delete("/api/gifts/{gift_id}/photo")
    def delete_photo(gift_id: int, request: Request, conn=Depends(get_conn)):
        old = gifts_mod.get_gift(conn, gift_id)["photo_path"]
        with db.transaction(conn):
            conn.execute("UPDATE gifts SET photo_path = NULL WHERE id = ?", (gift_id,))
            gifts_mod.touch(conn, gift_id, current_user(request))
            gifts_mod.log_photo(conn, gift_id, current_user(request), added=False)
        _remove_photo(old)
        return gifts_mod.get_gift(conn, gift_id)

    @app.get("/photos/{name}")
    def photo(name: str):
        path = settings.photo_dir / name
        if not PHOTO_NAME_RE.match(name) or not path.is_file():
            raise HTTPException(404, "No such photo")
        return FileResponse(
            path,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    # ---------------------------------------------------------- ideas (Plan page)

    @app.get("/api/ideas")
    def list_ideas(conn=Depends(get_conn)):
        """People and groups with gift ideas: open ones, and those given recently."""
        return ideas_mod.list_plan(conn)

    @app.post("/api/ideas", status_code=201)
    def create_idea(body: IdeaIn, request: Request, response: Response, conn=Depends(get_conn)):
        with db.transaction(conn):
            idea_id = ideas_mod.find_by_client_id(conn, body.client_id)
            if idea_id is not None:
                response.status_code = 200  # idempotent replay
            else:
                idea_id = ideas_mod.create_idea(conn, body.model_dump(), current_user(request))
            return ideas_mod.get_idea(conn, idea_id)

    @app.patch("/api/ideas/{idea_id}")
    def patch_idea(idea_id: int, body: IdeaPatch, conn=Depends(get_conn)):
        with db.transaction(conn):
            ideas_mod.update_idea(conn, idea_id, body.item, body.ordered, body.wrapped)
            return ideas_mod.get_idea(conn, idea_id)

    @app.delete("/api/ideas/{idea_id}", status_code=204)
    def delete_idea(idea_id: int, conn=Depends(get_conn)):
        with db.transaction(conn):
            ideas_mod.delete_idea(conn, idea_id)

    @app.delete("/api/people/{person_id}/ideas")
    def clear_ideas(
        person_id: int,
        through_id: int = Query(description="newest idea id to delete; later ones are kept"),
        conn=Depends(get_conn),
    ):
        """Take a person or group off the plan. Gifts already in the log stay."""
        with db.transaction(conn):
            return {"removed": ideas_mod.clear_person(conn, person_id, through_id)}

    @app.post("/api/ideas/{idea_id}/give")
    def give_idea(idea_id: int, body: GiveIn, request: Request, conn=Depends(get_conn)):
        """Add the idea to the gift log. Delete the resulting gift to undo."""
        with db.transaction(conn):
            gift_id = ideas_mod.give(conn, idea_id, body.model_dump(), current_user(request))
            return {
                "idea": ideas_mod.get_idea(conn, idea_id),
                "gift_id": gift_id,
                "possible_duplicates": gifts_mod.possible_duplicates(conn, gift_id),
            }

    # ---------------------------------------------------------- activity

    @app.get("/api/activity")
    def get_activity(
        limit: int = Query(50, ge=1, le=500),
        before: int | None = Query(None, description="id from `next_before` of the last page"),
        conn=Depends(get_conn),
    ):
        """Recent additions, edits and removals, newest first."""
        return activity.recent(conn, limit, before)

    # ---------------------------------------------------------- data safety

    @app.get("/api/export.csv")
    def export(conn=Depends(get_conn)):
        body = gifts_mod.export_csv(conn)
        fname = f"gift-log-{date.today().isoformat()}.csv"
        return Response(
            body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.post("/api/backup")
    def backup():
        """Write a manual backup (its own pool, separate from the nightly ones)."""
        path = backup_mod.backup_now(settings, "manual")
        return {"backup": path.name, **backup_mod.describe(settings.backup_dir)}

    @app.get("/api/backups")
    def list_backups():
        """Existing backups per pool (auto / manual), newest first."""
        return backup_mod.describe(settings.backup_dir)

    # ---------------------------------------------------------- frontend

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="text/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    # The page is a single-page app: "/" is the home screen and each page has
    # its own URL so it can be linked, bookmarked or used as a PWA shortcut.
    PAGES = ("/", "/add", "/plan", "/search", "/people", "/activity")

    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    for page in PAGES:
        app.add_api_route(page, index, methods=["GET"], include_in_schema=False)

    app.mount("/", AppFiles(directory=STATIC_DIR), name="static")
    return app


def app_factory() -> FastAPI:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    return create_app()
