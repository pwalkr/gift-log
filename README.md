# Gift Log

A small self-hosted app for keeping track of who gave what to whom, and when.
It's built for a phone: big buttons, little typing, quick search.

- **Add**: year and event are filled in for you; type the item, tap who it's from and who it's to, save. *Save & add another* keeps Year, Event and To filled, so a pile of presents for one kid goes quickly. Each save shows an **Undo** toast.
- **Search**: one box with live results: `lego`, `dino`, `nana`, `nana 2025`, `from mom last year`, `christmas 2024`, `to emma bday`. Tap a card to edit or delete it.
- **People**: rename people, add or remove aliases ("Nana" = "Grandma Smith"), merge duplicates, and set up groups ("The Smiths").
- **Data safety**: nightly and on-demand SQLite backups (30 of each kept, photos mirrored), CSV export, and an on-phone outbox so a flaky network never loses an entry.

Stack: FastAPI + SQLite (WAL, FTS5) in one container, with a plain-JS PWA frontend and no build step.

---

## Quick start (Docker Compose)

```bash
mkdir -p data    # the container runs as uid 1000; make sure it can write here
docker compose up -d --build
```

(If your own uid isn't 1000, run `sudo chown 1000:1000 data`.)

The app listens on `127.0.0.1:8000`. Point your reverse proxy at it (see
[Sign-in proxy](#sign-in-proxy-sso) below). Data is stored in `./data`:

```
data/
  gifts.db            SQLite database (plus -wal/-shm files while running)
  photos/             resized gift photos
  backups/            gifts-*.sqlite3 (nightly) and gifts-manual-*.sqlite3, plus photos/
```

Run it as **one** process (the default). SQLite and the built-in backup
scheduler expect a single worker.

## Build and run the image

These steps don't depend on any particular registry or host.

**Build** from the repository root. Dependencies are pinned in
`requirements.txt`, so a rebuild of the same commit gets the same packages.

```bash
docker build -t gift-log:$(git describe --tags --always) .
```

**Run.** The container needs one writable volume at `/data`:

```bash
docker run -d --name gift-log --restart unless-stopped \
  -p 127.0.0.1:8000:8000 \
  -v /srv/gift-log:/data \
  -e TZ=America/New_York \
  gift-log:<tag>
```

- Put it behind your authenticating reverse proxy and **don't publish the port
  anywhere else**: the app trusts the `USER_HEADER` it receives (see below).
- The volume must be writable by uid 1000.
- The container has a health check (`GET /api/health`) that `docker ps` shows.

**Publish** to a registry of your choice by tagging and pushing:

```bash
docker tag gift-log:<tag> <registry>/gift-log:<tag>
docker push <registry>/gift-log:<tag>
```

If the server's CPU architecture differs from the build machine (for example,
building on x86 for an ARM box), build for the target with
`docker buildx build --platform linux/arm64 …`.

**Move existing data** to a new server. Copy a backup snapshot, not the live
`gifts.db`, which may have uncommitted changes in its `-wal` file:

```bash
# Make a fresh snapshot: tap "Back up now" in the app, or run one of
DB_PATH=./data/gifts.db .venv/bin/python -m app.backup   # from a checkout
docker exec <container> python -m app.backup             # in a running container
cp data/backups/gifts-manual-<newest>.sqlite3 /srv/gift-log/gifts.db
cp -r data/photos /srv/gift-log/photos
chown -R 1000:1000 /srv/gift-log
```

**Docker Swarm or network storage.** The database is a single SQLite file,
so only one container may ever use it at a time:

- Run exactly one replica, with `update_config` and `rollback_config` set to
  `order: stop-first`. Never use start-first, global mode or scaling.
- If `/data` is on NFS, use NFSv4 with a `hard` mount and working file locking
  (no `nolock`). If the share can't lock reliably, keep `DB_PATH` on a local
  volume instead, pin the service to that node, and put `BACKUP_DIR` (and
  optionally `PHOTO_DIR`) on the share.
- Attach the service only to the proxy's overlay network, and don't publish
  port 8000.
- If the root filesystem is read-only, mount a tmpfs at `/tmp`: photo uploads
  can spool there.

**Upgrade.** Take a backup, then start the new image on the same volume.
Database migrations run automatically at startup and are recorded in
`schema_version`. To go back to an older image after a migration, also
restore the backup taken before the upgrade.

## Configuration

| Env var        | Default                    | Meaning |
|----------------|----------------------------|---------|
| `DB_PATH`      | `./data/gifts.db` (`/data/gifts.db` in Docker) | SQLite file. Put it on a mounted volume. |
| `PHOTO_DIR`    | `<DB dir>/photos`          | Where resized photos are stored. |
| `BACKUP_DIR`   | `<DB dir>/backups`         | Where backups go: nightly and manual snapshots, plus a `photos/` mirror. |
| `BACKUP_KEEP`  | `30`                       | How many automatic (nightly/startup) backups to keep. |
| `BACKUP_KEEP_MANUAL` | `30`                 | How many manual (**Back up now**) backups to keep. |
| `BACKUP_TIME`  | `03:30`                    | Local time (`HH:MM`) for the nightly backup, or `off`. |
| `TZ`           | `UTC`                      | Container time zone, used for `BACKUP_TIME`. |
| `USER_HEADER`  | `X-authentik-username`     | Request header in which your sign-in proxy passes the signed-in user (see [Sign-in proxy](#sign-in-proxy-sso)). Stored as `entered_by`. |
| `MAX_PHOTO_PX` | `1600`                     | Longest side of stored photos. |

Schema migrations (`app/migrations/NNN_name.sql`) run automatically at
startup. Each one is applied once and recorded in the `schema_version` table.

## Sign-in proxy (SSO)

The app has no login of its own. Put it behind a reverse proxy that handles
sign-in (forward auth or an auth proxy), for example Authentik, oauth2-proxy,
Authelia, Pomerium, Keycloak behind Traefik ForwardAuth, nginx `auth_request`,
Caddy `forward_auth`, Cloudflare Access or Tailscale Serve.

The app needs four things from it:

1. **Every request is authenticated**, apart from the paths in step 3.
2. **The proxy passes the signed-in user in a request header.** Set
   `USER_HEADER` to that header's name; the value is saved as `entered_by` /
   `updated_by`. The default is `X-authentik-username`. Common headers (check
   your provider's docs, since several depend on its settings):

   | Provider | Typical `USER_HEADER` |
   |---|---|
   | Authentik | `X-authentik-username` |
   | oauth2-proxy | `X-Forwarded-User` / `X-Forwarded-Email`, or `X-Auth-Request-User` with nginx `auth_request` |
   | Authelia | `Remote-User` |
   | Cloudflare Access | `Cf-Access-Authenticated-User-Email` |
   | Tailscale Serve | `Tailscale-User-Login` |

   Some send a username and some an email. If you switch providers, new
   entries show the new form; existing entries keep what was recorded.
3. **Optional but recommended: let two paths skip sign-in.**
   ```
   ^/manifest\.webmanifest$
   ^/icons/.*
   ```
   Android fetches these when installing or updating the app, sometimes
   without your session cookie. If that daily manifest check fails, Chrome can
   wait up to 30 days before checking again. The files hold no personal data.
   Your provider will have its own name for this setting: Authentik's
   "Unauthenticated Paths", oauth2-proxy's `--skip-auth-route`, an Authelia
   `bypass` rule, a Cloudflare Access "Bypass" policy, and so on.
4. **Nothing else can reach the app.** The app believes whatever user header
   it receives, so anyone who can reach port 8000 without going through the
   proxy can claim to be anyone. The compose file binds to `127.0.0.1` only;
   alternatively, drop `ports:` and attach the container only to the proxy's
   network. The proxy must also overwrite (not pass through) a copy of the
   header sent by the client. The providers above do.

**Session expiry.** The installed app can stay open for days, longer than the
proxy's session. When it runs out, the proxy redirects requests to its login
page (or answers 401), and the app treats that as "signed out", not as a
network error:
- If you aren't in the middle of typing, the app reloads itself through the
  proxy. While your login with the identity provider is still valid, that
  comes straight back signed in.
- If you are typing, the header shows **Signed out** with a **Sign in** button.
- Either way, the form is kept, and gifts saved in the meantime wait in the
  on-phone outbox and upload afterwards.

To make this rarer, lengthen the proxy's session (cookie or token lifetime)
and keep the identity provider's own login long-lived ("remember me" / "stay
signed in"). Then renewing is silent instead of asking for a password.

### Example: Authentik

1. Create a **Proxy Provider** (forward auth, single application or domain
   level, or the embedded outpost) and an **Application** for
   `https://gifts.example.com`. Bind it to the people who should have access.
2. Add the two paths above under **Unauthenticated Paths**.
3. Keep `USER_HEADER` at its default, `X-authentik-username`.
4. Session length: the provider's **Token validity**, and "Stay signed in" on
   the login stage.

## Add to Home screen (Android, Chrome)

1. Open `https://gifts.example.com` in Chrome and sign in.
2. Tap **⋮** → **Add to Home screen** → **Install** (on some versions it's
   called **Install app**).
3. Open **Gift Log** from the home screen. It runs full-screen like a normal
   app and opens on its home page. Long-press the icon for the **Add a gift**,
   **Search gifts** and **People** shortcuts.

The app needs HTTPS, which your proxy provides, to be installable.

## Using it

**Pages and links.** `/` is a home page with big buttons for the pages,
and each page has its own address you can bookmark or share:

| Address | Page |
|---|---|
| `/add` | Add a gift |
| `/plan` | Gift ideas per person or group: ordered, wrapped, given |
| `/search` | Search; `/search?q=from nana 2025` opens with that search filled in |
| `/people` | People, export and backups |
| `/activity` | Recent additions, edits and removals |

The bottom bar switches between pages (it's hidden on the home page, whose
buttons do the same), the title goes back home, and the phone's Back button
moves between pages you visited. (Old `/?tab=add` links
still work.)

**Event and year defaults.** In December and January, Event defaults to
Christmas. Otherwise it defaults to the event you used last. Year defaults to
this year, except that Christmas gifts entered in January default to *last*
year's Christmas. You can change either with one tap.

**Other occasions.** Choosing **Other** shows a field for the occasion
("Easter", "Father's Day"). Your most-used past occasions appear as chips
under it and narrow as you type; tap one to fill it in.

**From / To.** Start typing and tap a match. Names and aliases are matched
anywhere in the name, ignoring case. Recently used people show up as dashed
chips. If nobody matches, you can tap:
- **+ Add "Aunt Bee"** to create a new person, or
- **+ "Aunt Bee" is another name for…** to choose an existing person and add
  the name as their alias.

Gifts remember the exact name you used ("from Nana"). Searches and counts roll
up to the person behind it, so Nana, Grandma and Margaret all count as one
person.

**Groups.** Some gifts come from (or go to) several people together, such
as "The Smiths" or "Nana & Grandpa". Create a group on the **People** screen
(**+ Group**) and optionally list its members. Groups show up in the From and
To typeahead with a 👥 icon. A gift from a group is stored against the group
itself, not split between its members.

- Searching a person also finds their groups' gifts. Those cards are tagged
  **with The Smiths**.
- Searching a group shows the group's own gifts. Tap **👥 Include members'
  own gifts** to add gifts the members gave or got individually.
- On the People screen you can add or remove members, add a person to a
  group, and convert a person to a group or back. Converting keeps all gifts.
  A group can't contain another group, so a person who becomes a group leaves
  their groups, and a group that becomes a person loses its member list.

**Plan.** Keep gift ideas for a person or group, before they're gifts. Tap
**+ Person or group** to start a list, then add ideas to it.

- Tap a name to collapse that list to one line with its progress. The phone
  remembers which ones are collapsed.
- Each list is coloured by its open ideas: red while any isn't ordered, yellow
  once all are ordered, green once all are ordered and wrapped.
- Tick **Ordered** and **Wrapped** as you go. Tap an idea's text to edit it, or
  **×** to remove it (with Undo).
- **Remove from plan** at the bottom of a card deletes that person's ideas,
  after asking. Gifts already in the log stay.
- **Give** asks for the occasion and adds the idea to the gift log. From
  stays empty; open the gift to add who it's from, notes or a photo.
- Given ideas move to a **Given** list for 90 days; after that they're only in
  the gift log. Deleting the gift puts the idea back on the plan.
- Everyone who can sign in sees every idea, including ideas for themselves.
- Merging people moves their ideas. A person who still has ideas can't be
  deleted.

**Activity.** The Activity page lists recent changes, newest first, grouped by
day:
- who added, edited or removed which gift, and what an edit changed (for
  example *Item: "Kite" → "Big kite" · To: +Emma*)
- photo changes, and changes to people (added, renamed, aliases, group
  members, merges, removals)

A batch of additions or removals by one person, such as an import or a pile
of presents entered in one go, shows as a single row that expands. Tap an
entry to open the gift or person. Removed gifts are still described, but can't
be opened.

Gifts that existed before the activity log was added show up as "added" at
the time they were entered. Removals from before then weren't recorded.

**People list order.** The People tab lists the people you exchange gifts
with most, and most recently, first. Each gift counts less the older it is: it
halves every 2 years. Tap **A–Z** for alphabetical order; the phone remembers
your choice.

**Search syntax**

| You type | Means |
|---|---|
| `lego`, `dino` | item or notes start with the word (`saur` also finds dinosaur) |
| `nana` | gifts from **or** to anyone with a matching name or alias, including their groups' gifts |
| `from nana`, `by nana` | only gifts *from* that person (any of their aliases) or a group they're in |
| `to emma`, `for emma` | only gifts *to* that person or a group they're in |
| `from the smiths` | the group's own gifts; members' individual gifts only with the toggle |
| `2024`, `this year`, `last year` | year filter |
| `christmas`/`xmas`, `birthday`/`bday`, `other` | event filter |
| `last christmas` | Christmas, last year |
| `easter` | matches the event note on "Other" gifts |

Words combine with AND: `from mom lego 2024`. The chips under the search box
add *This year*, *Last year*, *Christmas* and *Birthday* filters.

**Slow or no network.** The Save button is disabled while a save is running,
so it can't fire twice. Every new gift carries a random `client_id`, and the
server ignores a repeat. If the server can't be reached, the gift (and its
photo) is kept in the phone's storage, a **"⟳ 1 waiting to upload"** badge
appears, and it uploads automatically when the connection returns. Tap the
badge to retry, edit or discard. Validation errors keep the form filled in and
show what's wrong.

## Several people at once

Any number of people can use the app at the same time; each new gift is
recorded with who added it (`entered_by`).

- **Editing the same gift:** if someone else saves a gift while you have it
  open, your save is refused instead of silently overwriting theirs. You'll see
  who changed it and when, and can **Load their version** or **Save mine
  anyway**. (Each gift has a `version` that goes up with every change;
  `updated_by` records who made the latest one.)
- **Logging the same present twice:** a new gift with the same item, year,
  occasion and recipient as an existing one is still saved, but the
  confirmation says it looks like a duplicate and offers **Undo**.
- **Adding the same new person at the same moment:** one person is created and
  the other phone picks them automatically.

## Backups and restore

Backups use SQLite's online backup API, so they're consistent while the app is
running. They live in `BACKUP_DIR` (default `data/backups/`), in two pools that
are pruned separately, so pressing the button many times never pushes out a
nightly backup:

| Pool | File name | Written | Kept |
|---|---|---|---|
| Automatic | `gifts-YYYYmmdd-HHMMSS.sqlite3` | at startup (if the newest is over 24 h old) and nightly at `BACKUP_TIME` | `BACKUP_KEEP` (30) |
| Manual | `gifts-manual-YYYYmmdd-HHMMSS.sqlite3` | **People** → **Back up now**, or the command below | `BACKUP_KEEP_MANUAL` (30) |

The People tab shows when the last nightly and manual backups were made. To
back up from the shell:

```bash
docker compose exec giftlog python -m app.backup          # manual pool
docker compose exec giftlog python -m app.backup --auto   # automatic pool
docker exec <container> python -m app.backup              # without Compose
```

**Photos** are files, not part of the database. Every backup copies any new
photos into `data/backups/photos/`. Photo file names are never reused, so that
folder only grows: a deleted or replaced photo can still be recovered.

**Backups are on the same disk as the database.** They protect you from
mistakes like a bad import or an accidental delete, but not from losing the
disk or the server. Copy the whole `data/` directory somewhere else on a
schedule, for example to a NAS or with restic or rsync. Alternatively, mount
`BACKUP_DIR` from another machine.

**Restore:**

```bash
docker compose stop giftlog
ls -t data/backups/*.sqlite3 | head               # pick one (newest first)
mv data/gifts.db data/gifts.db.broken             # keep the old one, just in case
rm -f data/gifts.db-wal data/gifts.db-shm         # stale WAL files must go
cp data/backups/gifts-20261211-033000.sqlite3 data/gifts.db
cp -n data/backups/photos/* data/photos/          # bring back any missing photos
docker compose start giftlog
```

To check a backup before restoring it:
`sqlite3 data/backups/<file> "PRAGMA integrity_check; SELECT count(*) FROM gifts;"`

**CSV export:** use **People** → **Export CSV**, or `GET /api/export.csv`. You
get one row per gift, with the aliases as entered (`from`), the real names
(`from_people`), and the recipients (`to`).

## Importing the old Google Sheet

1. In Google Sheets, use **File → Download → Comma-separated values**.
2. Save the file as `import/gifts.csv`. The `import/` folder is git-ignored,
   so it never gets committed.
3. Do a dry run. It shows how each column was interpreted and what would be
   created:
   ```bash
   .venv/bin/python scripts/import_csv.py import/gifts.csv --db data/gifts.db --dry-run
   ```
   If a column is guessed wrong, force it with `--map item="Gift idea"`,
   `--map from="Given by"`, and so on. Rows with no year can get one from
   `--default-year 2019`.
4. Run it for real. It asks about names that look like the same person
   (`Grandma` / `Grandma Smith`, or a near-match to someone already in the
   database) and which name to display, then asks for a final **yes** before
   writing anything:
   ```bash
   .venv/bin/python scripts/import_csv.py import/gifts.csv --db data/gifts.db
   ```
   In Docker, mount the CSV and run it inside the container:
   `docker compose run --rm -v ./import:/import giftlog python scripts/import_csv.py /import/gifts.csv`

The import is safe to repeat: rows that were already imported are skipped.
Names that differ only in capitalisation ("nana" / "Nana") are merged
automatically. Cells such as "Mom & Dad" or "Emma, Leo" are split into
separate people.

## JSON API

The frontend uses the same API you can call from scripts, Home Assistant or an
MCP server. Interactive docs are at `/docs`.

| Method & path | What |
|---|---|
| `GET /api/gifts?q=…&limit=…&include_members=…` | search (same syntax as the app); returns `{parsed, total, results}`. Each result has `via_groups`; `parsed.groups` lists matched groups |
| `POST /api/gifts` | create; see below. The response includes `possible_duplicates` |
| `GET/PUT/DELETE /api/gifts/{id}` | read / replace / delete. Send the gift's `version` with a PUT to get a `409` (with the current gift) if someone changed it in between |
| `POST/DELETE /api/gifts/{id}/photo` | upload (multipart `file`) or remove a photo |
| `GET /api/people`, `POST /api/people` `{name, kind?, member_ids?}` | list (most frequent/recent first; each entry has `score` and `last_year`) / create people or groups (`kind`: `person` or `group`) |
| `GET/PATCH/DELETE /api/people/{id}` | read / rename, edit notes or convert `kind` / delete (only if they have no gifts) |
| `POST /api/people/{group_id}/members` `{person_id}`, `DELETE /api/people/{group_id}/members/{person_id}` | add / remove a group member |
| `POST /api/people/{id}/aliases` `{alias}` | add alias |
| `DELETE /api/aliases/{id}` | remove alias (its gifts move to the person's own name) |
| `POST /api/people/{id}/merge` `{source_id}` | merge `source_id` into `id` (both must be people, or both groups) |
| `GET /api/people/suggest?q=` / `GET /api/people/recent?side=from\|to` | typeahead / recent |
| `GET /api/export.csv`, `POST /api/backup`, `GET /api/backups` | CSV export / write a manual backup / list both backup pools |
| `GET /api/ideas`, `POST /api/ideas` `{person_id, item, ordered?, wrapped?, client_id?}` | gift ideas grouped by person/group / add one |
| `PATCH/DELETE /api/ideas/{id}` `{item?, ordered?, wrapped?}` | change only the fields sent / remove |
| `DELETE /api/people/{id}/ideas?through_id=` | take someone off the plan: delete their ideas up to that idea id |
| `POST /api/ideas/{id}/give` `{year, event, event_note?}` | add the idea to the gift log (safe to repeat); returns `gift_id` |
| `GET /api/activity?limit=&before=` | recent changes, newest first; page with `before` = `next_before`. Each entry has `user`, `entity` (gift/person), `action`, a `data` snapshot, and `exists` |
| `GET /api/health`, `GET /api/meta` | schema version / signed-in user, defaults and past occasions for the form |

Create a gift by name. `create_missing` adds unknown people instead of
returning a 422:

```bash
curl -X POST https://gifts.example.com/api/gifts \
  -H 'Content-Type: application/json' \
  -d '{"year": 2026, "event": "Christmas", "item": "Lego castle",
       "from_names": ["Nana"], "to_names": ["Emma"], "create_missing": true,
       "client_id": "optional-idempotency-key"}'
```

`event` is one of `Birthday`, `Christmas` or `Other`, with an optional
`event_note` such as "Easter". You can pass `from_alias_ids` / `to_person_ids`
instead of names.

**Scripts and agents** go through the sign-in proxy like everyone else, using
whatever non-interactive credentials your provider offers for a service
account. Changes then show that account as `entered_by` / `updated_by`.
Examples:

- **Authentik:** a service account with an **app password**, sent as HTTP
  Basic auth. This needs "Intercept header authentication" on the proxy
  provider, which is on by default:
  `curl -u "giftlog-agent:$APP_PASSWORD" https://gifts.example.com/api/gifts?q=lego`
- **oauth2-proxy:** a bearer token (JWT) from your identity provider, with
  `--skip-jwt-bearer-tokens` enabled.
- **Cloudflare Access:** a service token, sent in the `CF-Access-Client-Id` and
  `CF-Access-Client-Secret` headers.

Don't call the container directly with a hand-written user header. That
header is the app's only notion of identity, so anything that can reach port
8000 without the proxy can pretend to be anyone.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
DB_PATH=./data/dev/gifts.db BACKUP_TIME=off \
  .venv/bin/uvicorn app.main:app_factory --factory --reload --port 8765
```

To send a user header while testing locally:
`curl -H 'X-authentik-username: me' localhost:8765/api/meta`.

Code layout, conventions, testing expectations and the commit format are in
[AGENTS.md](AGENTS.md).
