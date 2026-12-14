# AGENTS.md

Instructions for coding agents working on Gift Log. For what the app does,
deployment, environment variables, backup/restore and the API reference, read
[README.md](README.md). This file covers how to work on the code.

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

.venv/bin/pytest                       # all tests (temp SQLite DBs, ~2 s)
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
                   static files (AppFiles: Cache-Control no-cache), backup scheduler
app/db.py          connect() / transaction() / migrate() / like_escape()
app/migrations/    NNN_name.sql, applied at startup, tracked in schema_version
app/people.py      people, groups + aliases: lookup, typeahead, rename, aliases,
                   members, kind conversion, merge, frequency/recency ranking
app/search.py      parse_query() (pure) + search() (SQL) + hydrate()
app/gifts.py       gift create/update/delete, version check (EditConflict),
                   possible duplicates, CSV export
app/ideas.py       Plan page: gift ideas, ordered/wrapped, give() -> gift
app/activity.py    activity log: snapshots, edit diffs, log(), recent()
app/backup.py      online backup in two pools (auto/manual) + photo mirror +
                   prune + nightly scheduler; `python -m app.backup [--auto]`
app/config.py      Settings from env vars
static/            index.html, app.js, style.css, sw.js, manifest: plain JS PWA, no build
scripts/           import_csv.py (one-time Google Sheet import), make_icons.py
tests/             test_parser, test_people, test_groups, test_conflicts,
                   test_backup, test_activity, test_ideas, test_api, test_import
                   (+ conftest)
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
- `activity` (migration 004) has one row per change, with a JSON snapshot in
  `data`, so removed things can still be described. `gift_id`/`person_id`
  are deliberately not foreign keys.
  - Gift changes are logged inside `gifts.py` (`create_gift`, `update_gift`
    with a field diff and skipped when nothing changed, `delete_gift`,
    `log_photo`), so the API, scripts and the importer are all covered.
  - People changes are logged by the routes in `main.py` (`log_person`).
  - **Any new code path that changes a gift or person must log activity in
    the same transaction**, and get a test in `tests/test_activity.py`.
- `ideas` (migration 005) belong to a person or group. "Given" means
  `gift_id` is set: `ideas.give()` creates the gift through `create_gift()`
  and links it, and deleting the gift re-opens the idea (`ON DELETE SET
  NULL`). Ideas themselves aren't in the activity log. `merge_people()` moves
  them, and `delete_person()` refuses while there are any.
- `gifts_fts` is an external-content FTS5 table over `item` and `notes`,
  synced by triggers. Any new text column you want searchable needs a
  migration that changes the table and its triggers.
- `gifts.client_id` is an idempotency key. Re-POSTing the same one returns
  the existing gift with a 200. The frontend outbox and the CSV importer both
  depend on this.
- `gifts.version` goes up on every change, including photo upload and
  removal, through `gifts.touch()`. `updated_by` records who made the last
  change (migration 003). A PUT that sends a stale `version` gets
  `EditConflict` → 409 with the current gift. The check and the write share
  one `BEGIN IMMEDIATE`, so two simultaneous saves can't both win. Any new
  code path that changes a gift must call `touch()`.

### Layering

Routes in `main.py` stay thin. They validate with Pydantic, open a
`db.transaction(conn)`, and call functions in `people.py`, `gifts.py` or
`search.py`. Domain functions raise:

- `NotFound` (404)
- `Conflict` (409, carries the existing `person`)
- `gifts.EditConflict` (409, carries the `current` gift)
- `ValueError` (400)

They never raise `HTTPException`, because the importer and the tests call them
directly.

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
- Never use `window.prompt()`, `confirm()`, `alert()` or `<datalist>`. Some
  embedded browsers don't support them (prompt() throws) or draw popups you
  can't tap. Use `askText()` / `askConfirm()` / `Ask.open()` for dialogs, and
  in-app chips for suggestions.
- Don't infer "the keyboard is open" from focus. `watchKeyboard()` hides the
  tab bar only when a text field is focused *and* the viewport has shrunk.
  Focus fields from script with `{ preventScroll: true }`.
- Pages have URLs: `/` (home), `/add`, `/plan`, `/search` (`?q=` kept in
  sync), `/people` and `/activity`. The server serves the same `index.html` for each (`PAGES` in
  `app/main.py`); the client maps the path with `pageFromPath()`.
  - Switch pages with `App.tab(name, { nav })`: `"push"` when the user
    navigates, `"replace"` (the default) for moves the app makes itself,
    `"none"` from `popstate`.
  - Page links are `<a href data-tab>`, intercepted by one delegated click
    handler.
  - To add a page, add it to both `PAGES` lists, add a
    `<section id="tab-…">` and a home-screen button, and load it in
    `App.tab()`. Editing a gift from a page returns to that page
    (`App.returnTo`).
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
  Static files are served with `Cache-Control: no-cache` (`AppFiles`). Keep
  it that way, or upgrades can pair a new page with an old script.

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
- Adding a migration changes the expected schema version. Update
  `test_health_and_migrations` and `test_migrations_idempotent` in
  `test_api.py`, and the `migrate()` results asserted in `test_groups.py` and
  `test_activity.py`.
- For UI changes, also run the dev server and check the flow at 390×844, on
  a **throwaway database** with made-up data. Tests don't cover the frontend.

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

## Lessons learned

Things that went wrong or nearly did while building this. Each is a rule now.

**Privacy**
- Never point a dev server, screenshots or browser checks at the real
  database. A screenshot of the People tab showed real names. For UI checks,
  start a server on a throwaway `DB_PATH` with made-up data, and check real
  data with scripts that print counts only.
- Made-up names means *all* names: test usernames, fixtures, examples and
  commit messages. Real family first names once slipped into
  `test_conflicts.py` and had to be rewritten out of unpushed history. Before
  any push, grep the outgoing history: `git log -p origin/<branch>..HEAD`.
- Keep the registry, server and hostnames of the real deployment out of the
  repo. README examples use placeholders.

**Real data**
- A `--reload` dev server on the real `DB_PATH` applies new migrations to the
  real database the moment the code changes. Take a backup first, or don't
  run it against real data while changing schema.
- Copy a backup snapshot (`python -m app.backup`), never the live `gifts.db`,
  which can have uncommitted pages in its `-wal` file.
- Imports and other bulk data changes: back up, use stable `client_id`s so a
  re-run is a no-op, run everything in one transaction, check that each name
  resolves before writing, and verify with counts afterwards.

**Browsers and testing**
- The desktop app's embedded browser is not a phone. It doesn't support
  `prompt()`, its `<datalist>` popup isn't clickable, a service worker there
  couldn't reach the dev server (hence no service worker on dev hosts), and
  while the pane is hidden it doesn't fire focus/blur or resize events. If an
  event-driven check fails there, dispatch the event yourself to test the
  logic, and leave the final check to a real phone.
- An expired auth-proxy session looked like a network outage ("Can't reach
  the server") for days. `fetch()` follows the proxy's redirect to the login
  domain, and the cross-origin response is blocked (CORS) and thrown as a
  `TypeError`. `api()` therefore uses `redirect: "manual"`. An
  `opaqueredirect`, 401 or HTML response means signed out, and `Auth`
  re-signs in with a full page load (saving and restoring the form; outbox
  entries upload afterwards). Don't remove that option.
  - To test it, put the app behind a fake proxy that redirects to a
    *different origin*, and only signs back in on a real page load
    (`Sec-Fetch-Mode: navigate`), like real SSO proxies. Otherwise the test passes
    for the wrong reason.
- Without `Cache-Control`, browsers reuse stale `app.js`/`style.css`. If a UI
  change doesn't show up after reload, suspect caching before your code.

**SQLite and deployment**
- One writer, ever: a single replica, stop-first updates. On NFS, locking
  must work (no `nolock`).
- SQLite's math functions (`power()`, …) are a compile-time option. Do maths
  in Python. JSON functions are built in (3.38+; the image has 3.46). In
  `json_object()`, wrap a subquery that returns JSON in `json(...)`, or it's
  stored as a string.
- The image runs Python 3.13 and local dev may be newer. After changing
  `requirements.txt`, check `pip check` inside the built image.

**Editing files with scripts**
- Use exact-match replacements that assert the expected count, and fix the
  count rather than loosening the check. That caught several wrong
  assumptions here before anything was written.
- `sed` replacements whose text contains the delimiter (`#`, `/`) fail half
  way through a `&&` chain. Prefer Python for multi-line or punctuation-heavy
  edits.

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
- Fixes found while testing a feature that hasn't been merged yet get folded
  into that feature's commit before merge (with the message updated), not
  left as separate `fix` commits. Check that every rewritten commit still
  passes the tests, and that the final tree is identical. Rewriting pushed
  history needs the owner's OK and `--force-with-lease`.
- Commit when work is done. Pushing (git or images) always needs the owner's
  OK.

Examples:

```
feat(search): support "last birthday" shorthand
fix(ui): keep From chips when save fails validation
feat(db)!: store event as a lookup table
```
