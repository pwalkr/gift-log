# AGENTS.md

Instructions for coding agents working on Gift Log. For what the app does,
deployment, environment variables, backup/restore and the API reference, read
[README.md](README.md). This file covers how to work on the code.

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

.venv/bin/pytest                       # all tests (temp SQLite DBs, ~6 s)
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/ruff format . && .venv/bin/ruff check --fix .   # auto-fix

# dev server on :8765 with a throwaway DB
DB_PATH=./data/dev/gifts.db BACKUP_TIME=off \
  .venv/bin/uvicorn app.main:app_factory --factory --reload --port 8765

docker build -t giftlog .              # image build
.venv/bin/python scripts/make_icons.py # regenerate static/icons/*.png
```

The dev server, tests, ruff and the Docker build need to stay green before you
commit. `node --check static/app.js` is a quick syntax check for the frontend.

## Dependencies

- `requirements.in`: the direct runtime dependencies, with loose version
  ranges. This is the file you edit.
- `requirements.txt`: every runtime package pinned exactly, including indirect
  ones. It's generated, so don't edit it by hand. The Dockerfile installs from
  it.
- `requirements-dev.txt`: `-r requirements.txt` plus pinned pytest, httpx and
  ruff.

To add or upgrade a dependency, edit `requirements.in` and regenerate the lock
in a clean virtualenv, so dev tools don't leak in:

```bash
python3 -m venv /tmp/lock && /tmp/lock/bin/pip install -r requirements.in
{ echo "# Generated from requirements.in — do not edit by hand."; \
  echo "# Regenerate: see \"Dependencies\" in AGENTS.md."; \
  /tmp/lock/bin/pip freeze --exclude-editable | sort -f; } > requirements.txt
rm -rf /tmp/lock
```

Then run the tests, and check the image: `docker build` and `pip check`
inside it. Commit as `build(deps): …`.

## Architecture

```
app/main.py        FastAPI app factory: routes, request models, error mapping,
                   static files, backup scheduler (lifespan)
app/db.py          connect() / transaction() / migrate() / like_escape()
app/migrations/    NNN_name.sql, applied at startup, tracked in schema_version
app/people.py      people + aliases: lookup, typeahead, rename, alias add/remove, merge
app/search.py      parse_query() (pure) + search() (SQL) + hydrate()
app/gifts.py       gift create/update/delete, CSV export
app/backup.py      online backup + prune + nightly scheduler; `python -m app.backup`
app/config.py      Settings from env vars
static/            index.html, app.js, style.css, sw.js, manifest: plain JS PWA, no build
scripts/           import_csv.py (one-time Google Sheet import), make_icons.py
tests/             test_parser, test_people, test_groups, test_api, test_import (+ conftest)
```

### Data model

- `people` has a display `name`. `aliases` (case-insensitive unique) holds
  every name a person goes by. Triggers give every person an alias equal to
  their own name, and keep the old name as an alias on rename.
- `gift_from` stores the **alias** used ("from Nana"). `gift_to` stores the
  **person**. Queries roll up from an alias to its person through
  `aliases.person_id`. Keep both behaviours: the UI shows the alias as entered
  and the real name next to it.
- **Groups** are rows in `people` with `kind = 'group'`. They have aliases and
  are put on gifts like people. A gift from a group stores the group, never
  its members. `group_members` (group → person) is optional, and groups can't
  contain groups. Triggers in `002_groups.sql` enforce this, and
  `people.set_kind()` clears memberships before converting.
- Search group semantics live in `search._expand()`. A matched person also
  matches their groups (results get `via_groups` tags). A matched group
  matches its members only with `include_members`. Merges require both sides
  to be the same kind.
- `gifts_fts` is an external-content FTS5 table over `item` and `notes`,
  synced by triggers. Any new text column you want searchable needs a
  migration that changes the table and its triggers.
- `gifts.client_id` is an idempotency key. Re-POSTing the same one returns
  the existing gift with a 200. The frontend outbox and the CSV importer both
  depend on this.

### Layering

Routes in `main.py` stay thin. They validate with Pydantic, open a
`db.transaction(conn)`, and call functions in `people.py`, `gifts.py` or
`search.py`. Domain functions raise `NotFound`, `Conflict` (409, carries the
existing `person`) or `ValueError` (400). They never raise `HTTPException`,
because the importer and the tests call them directly.

## Code conventions

**Python**
- Ruff is configured in `ruff.toml`: 100-character lines, double quotes,
  sorted imports. Target Python 3.12 or later.
- Use plain SQL through `sqlite3`, with no ORM. Always use `?` or `:name`
  parameters. Pass user text in `LIKE` through `like_escape()` with
  `ESCAPE '\'`.
- Connections are in autocommit mode. Wrap every write in
  `with db.transaction(conn):`, which runs `BEGIN IMMEDIATE`, then
  `COMMIT` or `ROLLBACK`.
- Timestamps are UTC ISO strings from `db.utcnow()`. Local time is only used
  for the backup schedule.
- Schema changes go in a **new** `app/migrations/NNN_description.sql`.
  Applied versions are skipped, so editing an old file does nothing on
  existing databases. Each file runs in one transaction.
- Normalise people names with `people.clean_name()`, which trims and
  collapses whitespace.

**Frontend** (`static/`)
- Plain ES2020+ in a single `app.js`, built with the `h()` DOM helper. There
  is no framework and no bundler, and the files are served as-is.
- Design for a ~390px-wide Android Chrome screen first:
  - tap targets at least 48px (`--tap`)
  - no horizontal scroll
  - light and dark mode through the CSS variables in `:root` and
    `prefers-color-scheme`
- Make all network calls through `api()`. It classifies failures (network,
  timeout, auth, server, client), and `ApiError.retryable` decides whether a
  new gift goes to the `Outbox`.
- Never drop a user's entry. On failure, keep the form filled or queue the
  entry, and show a visible error or toast. Disable buttons while a request
  is in flight.
- The service worker is registered only on real hosts. On `localhost`,
  `127.0.0.1` and other dev addresses, `setupServiceWorker()` removes any old
  worker and its caches instead, so dev reloads always get fresh files. To
  test offline behaviour, use the HTTPS deployment.
- When you change the files listed in `SHELL` in `sw.js`, or need clients to
  pick up new assets, bump `CACHE` there. Never cache `/api/` or `/photos/`.

## Testing

- Every behaviour change needs a test:
  - parser rules go in `tests/test_parser.py` (pure, pass a fixed `today`)
  - alias, rename and merge logic go in `tests/test_people.py` (service
    layer, `conn` fixture); group rules and group search go in
    `tests/test_groups.py`
  - routes go in `tests/test_api.py` (`client` fixture, a `TestClient` on a
    temp DB)
  - the importer goes in `tests/test_import.py`
- Tests must never touch `./data` or a real database. Use the `settings`,
  `conn` and `client` fixtures, which live in `tmp_path`.
- For UI changes, also run the dev server and check the flow at 390×844.
  Tests don't cover the frontend.

## Private data (hard rule)

This repository sits next to real family data. Never commit, print, paste,
summarise into chat, or send to any external service the contents of:

- `import/` (Google Sheet exports; only `import/.gitkeep` is tracked)
- `data/` (the live DB, `-wal`/`-shm` files, `backups/`, `photos/`)
- any `*.db`, `*.sqlite3` or `*.csv` file that isn't a test fixture

When you need to inspect a real CSV, for example to fix column mapping, report
only structure: the header names, row counts, and which columns were
detected. Never quote rows. Use made-up names in tests, fixtures, examples and
commit messages. Before committing, check `git status` for anything under
`import/` or `data/`.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/) with a scope:

```
<type>(<scope>): <imperative summary, lower case, no period>

<optional body: what and why, wrapped at ~72 chars>
```

- **Types:** `feat`, `fix`, `perf`, `refactor`, `test`, `docs`, `style`,
  `build`, `ci`, `chore`.
- **Scopes:** `api`, `ui`, `db` (schema/migrations), `search`, `people`,
  `import`, `backup`, `pwa` (service worker/manifest/icons), `docker`,
  `docs`, `tests`, `tooling`, `deps`.
- Add `!` after the scope, plus a `BREAKING CHANGE:` footer, for
  incompatible API or schema changes.
- Keep each commit to one logical change, with tests and lint passing.

Examples:

```
feat(search): support "last birthday" shorthand
fix(ui): keep From chips when save fails validation
feat(db)!: store event as a lookup table
```
