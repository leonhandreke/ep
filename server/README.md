# EP server

FastAPI + SQLModel + Alembic on Postgres 18, Python 3.15. Design: [`../docs/history/backend.md`](../docs/history/backend.md).

The database layer is **synchronous** (SQLModel `Session`, psycopg 3, plain `def`
endpoints run in FastAPI's thread pool). Keep it that way.

Configuration is in `pyproject.toml` wherever the tool allows it (uv, Alembic, pytest,
ruff, ty). Git hooks are configured in `prek.toml` (repo root: builtin checks on all
files; `server/`: ruff, ty, `uv lock --check`).

## Services and mounts

`docker compose` (run in `server/`) starts:

| Service | What | Host port |
|---|---|---|
| `db` | Postgres 18, user/password/db `ep`/`ep`/`ep` | `127.0.0.1:5432` |
| `api` | `uvicorn ep.main:app` with `EP_RUN_WORKER=1`: API, Procrastinate worker (import queue) and watcher in one process | `8000` |

Run exactly one `api` process (no `uvicorn --workers`, no replicas): each would run its
own import worker and watcher, and a starting worker re-queues jobs it thinks were
interrupted. `python -m ep.jobs.worker` still runs the worker and the watcher alone, next
to an API started without `EP_RUN_WORKER`.

`api` has these mounts:

| Host | Container | Mode |
|---|---|---|
| `~/Music/ep-Library` | `/library` | read-write (repository `library`, managed) |
| `~/Music/Library` | `/watch/Library` | **read-only** (repository `music`, watched) |
| `./ep.toml` | `/etc/ep/ep.toml` | read-only (the settings file) |

## Repositories

Every file EP knows is in a *repository*: a named directory, configured in the settings
(`ep/repositories.py`). Files are stored and shown as `ep://<repository>/<path>` URIs,
never as paths on the server or a client: moving a repository is changing its `path` in
the settings, but its name must not change once files in it are imported. Exactly one
repository is `managed` (EP downloads into it and keeps covers in its `_covers/`); a
`watched` one has new album folders imported by the watcher. Imports name a download
after the metadata they had (`Artist/Release Group/NN Title.ext`); once the catalogue is
fixed, `POST /sources/{id}/move` (`dry_run=true` to preview) moves a managed file to where
an import would put it now (`ep/relocate.py`). Watched repositories are never written. Folder imports
(`POST /imports`, `POST /repositories/{name}/scan`) only take folders inside a
repository. `GET /repositories` lists them.

## Settings

Environment variables, over the TOML file named by `EP_CONFIG` (same names without the
`EP_` prefix: `ep.toml` is the compose services' file), over the defaults
(`ep/settings.py`).

| Variable | Default | Meaning |
|---|---|---|
| `EP_CONFIG` | none | the settings file (TOML) |
| `EP_DATABASE_URL` | `postgresql+psycopg://ep:ep@localhost:5432/ep` | SQLAlchemy URL |
| `EP_REPOSITORIES` | `{"library": {"path": "/library", "managed": true}}` | the repositories: name → `{"path", "managed", "watched"}` (JSON; in the file a `[repositories.<name>]` table each), merged with the file's by name |
| `EP_TEST_DATABASE_URL` | `EP_DATABASE_URL` with database `ep_test` | used by tests only |
| `EP_RUN_WORKER` | `false` | run the import worker and the watcher inside the API process (compose sets it; without it, run `python -m ep.jobs.worker` next to the API) |
| `EP_WATCH_POLLING` | `false` | watcher: poll the watched repositories instead of taking file system events (inotify), for mounts that drop them (Docker bind mounts on macOS; `ep.toml` sets it) |
| `EP_WATCH_POLL_SECONDS` | `30` | watcher: seconds between polls, with `EP_WATCH_POLLING` |
| `EP_WATCH_SETTLE_SECONDS` | `60` | watcher: quiet time before a changed folder is imported |
| `EP_WATCH_RESCAN_SECONDS` | `900` | watcher: seconds between full rescans |
| `EP_YTDLP_ARGS` | `[]` | extra yt-dlp arguments for every call (JSON list), e.g. `["--cookies", "/cookies/youtube.txt"]` when YouTube asks to sign in ("confirm you're not a bot"); yt-dlp writes refreshed cookies back, so mount the file writable |
| `EP_RELAY` | `false` | send Bandcamp and YouTube requests (pages, yt-dlp, covers) through a connected EP client's internet connection (`ep/relay.py`): their jobs are `waiting_for_proxy` until a client connects to `/relay/control`. Needs `EP_RUN_WORKER` (the relay lives in the API process) |
| `EP_ACOUSTID_API_KEY` | none | AcoustID application API key: radio entries are also identified by a Chromaprint fingerprint of their slice, and YouTube videos and folder albums that text and tags leave open by theirs (`ep.importers.fingerprints`, `ep.importers.recordings`; needs `ffmpeg` and `fpcalc` on the `PATH`). Unset: off |
| `EP_ACOUSTID_USER_KEY` | none | AcoustID user API key, sent with lookups when set (AcoustID announces it as required from 2027) |
| `EP_DISCOGS_TOKEN` | none | Discogs personal access token: which release of a release group to take also by how many Discogs users have each in their collection, with ListenBrainz listeners (`ep.metadata.popularity`; only releases MusicBrainz links to Discogs). Unset: ListenBrainz alone |
| `EP_AUTH_USERNAME`, `EP_AUTH_PASSWORD` | none | HTTP Basic credentials, required for every request when both are set (see Authentication). Unset: no authentication |
| `EP_PUBLIC_URL` | none | the address the server is reached at from outside (`https://ep.example.org`): share links (`GET /share-links/{kind}/{id}`) start with it. Unset: no share links (409) |
| `EP_SHARE_DIR` | `server/share/out` (`/app/share/out` in the image) | the share page's static build, served at `/share` |

## Start, migrate

```sh
cd server
docker compose up -d --build
docker compose run --rm api alembic upgrade head
curl localhost:8000/health        # {"status":"ok","database":"ok"}
docker compose down               # stop (data stays in the db-data volume)
```

On the host instead, with only Postgres in Docker (one process, as in compose: API,
import worker and watcher; with `--reload`, a reload waits for a running import to
finish):

```sh
cd server
docker compose up -d db
uv run alembic upgrade head
EP_RUN_WORKER=1 EP_REPOSITORIES="{\"library\": {\"path\": \"$HOME/Music/ep-Library\", \"managed\": true}, \"music\": {\"path\": \"$HOME/Music/Library\", \"watched\": true}}" \
    uv run uvicorn ep.main:app --port 8000 --reload
```

New migration after changing models (models must be imported in `ep/models/__init__.py`):

```sh
uv run alembic revision --autogenerate -m "add catalogue"
```

## API conventions

- The API is served under `/api` (`ep.API_PREFIX`): `GET /api/artists`, ... Paths
  below and in docstrings leave the prefix out; paths the API gives out (`cover_url`,
  `stream_url`) include it. Outside it: `/health` (also `/api/health`), the Subsonic API
  (`/subsonic`) and `/openapi.json`.
- Module layout (`ep/api/`): one router per resource (`artists`, `recordings`,
  `radio`, `playlists`, ...); routers never import each other. What several share lives
  outside them: `deps` (dependencies, `get_or_404`/`found_or_404`, `get_or_422`, artist
  credits from input), `errors` (error bodies, `not_found`, `unprocessable`), `inputs`
  (request input checked and turned into rows: folder paths, sources added or changed),
  `entities` (`EntityRead` of mixed types) and the package `reads` (response builders:
  `playback`, `tracks`, `radio` with episode track playback and radio appearances,
  `sources`, `imports`, `notes`, `tags`, and `orders`, list orders several endpoints
  use). Changes that are more than setting fields are domain functions outside the API
  (`ep.radio.change_episode_track`, `ep.playlists`), which endpoints validate for and
  call. A detail read is its row's read plus its own fields: `Read.from_row(row,
  counts=...)`.
- List endpoints load what they render in a fixed number of queries, however many rows:
  eager-load relationships (`ep.credits.with_credit` for artist credits, `joinedload`/
  `selectinload`/`contains_eager`), never a lazy load per row.
  `tests/test_query_counts.py` counts the statements. Index a column a query filters or
  joins on (Postgres does not index foreign keys) unless a unique constraint starts
  with it.

- Paged lists take `limit` (1–1000, default 100) and `offset` (`ep.api.deps.PageDep`)
  and return a bare JSON array; every one reports the length of the whole list (with
  its filters) in the `X-Total-Count` header (`Paging.apply`; `responses=PAGED`
  documents it, `tests/test_openapi.py` checks that every endpoint with `offset` does).
- The OpenAPI document is committed as `openapi.json` (clients are generated from it):
  `uv run python -m ep.openapi` rewrites it, `--check` tells whether it is current, and
  `tests/test_openapi.py` fails when it is stale. It is generated (about 14,000 lines, left
  out of searches by the root `.ignore`): read a part of it with `jq`
  (`jq '.paths["/api/playlists"]' openapi.json`) rather than the whole file. Operation IDs are
  the endpoint function names (`list_artists`, ...): keep them unique. Request and response bodies are named
  schemas (no generated `Body_...`); uploads are the raw file
  (`PUT /covers/release-group/{id}` with `Content-Type: image/png`, ...).
- `PATCH` bodies default every field to `pydantic.MISSING`: an omitted field is left
  alone, an explicit `null` clears a nullable field (as in JSON Merge Patch), and a
  non-nullable field rejects `null` (422). The schema says which fields are nullable
  (`anyOf` with `null`); clients must be able to send an explicit `null`.
- Timestamps in responses (`ep.models.base.Timestamp`) are RFC 3339 in UTC with exactly
  three fractional digits (`2026-11-15T21:02:07.123Z`): configure the client's date
  decoding for fractional seconds (e.g. `.iso8601WithFractionalSeconds` in
  swift-openapi-runtime). Timestamps in requests may have any precision and offset.
  Partial dates (release dates) are strings `YYYY[-MM[-DD]]`.
- Constraint violations (`IntegrityError` on flush or commit) become `409` through an app
  exception handler (`ep.api.errors`); endpoints just call `session.commit()`. Document
  expected errors per route with `responses=NOT_FOUND | CONFLICT` (body `ErrorRead`).
  A value the database cannot store (`DataError`: a NUL character, a number out of
  range) is a `422` in the `HTTPValidationError` shape, never a 500.
- Request bodies have no required nullable fields: a field that may be null has a
  default, so clients may leave it out (`NoteWrite.base_updated_at`).
- Text ranges in responses (`TextRange`: note links, snippet highlights) are in UTF-16
  code units, `end` exclusive, as NSString/NSRange count; the schema says so.
- A body that references a missing row is a `422` in FastAPI's `HTTPValidationError`
  shape (`ep.api.deps.get_or_422`), never a bare string detail.
- Artist credits are shared and never edited in place; use `ep.credits`
  (`get_or_create_artist_credit`, `delete_artist_credit_if_unused`).
- `external_id`, `note` and `entity_tag` have no foreign key to the entity: deleting an
  entity must call `ep.external_ids.delete_external_ids` and
  `ep.notes.store.delete_annotations` (note and tags deleted, links to it unresolved).
  Deleting as a side effect (radio clean-up) must spare annotated entities
  (`ep.notes.store.annotated`).
- Entities named in a path by "MBID or ID" (`/notes`, `/backlinks`, `/entity-tags`,
  `/entity-details`, `/resolve/{type}/{id}`) go through `ep.entities.resolve_ref`; mixed-type lists render entities
  with `ep.api.entities.entity_reads` (`EntityRead`: title, subtitle, cover, link).

## Authentication

Off by default (the server is meant for the tailnet). With `EP_AUTH_USERNAME` and
`EP_AUTH_PASSWORD` set, every request needs HTTP Basic auth with them (`ep.auth`): the
API (401 with `WWW-Authenticate` otherwise), the relay's WebSockets (refused), and the
Subsonic API (its own `u`/`p` or `u`/`t`/`s` parameters, or the header; error 40
otherwise). `/health` stays open, and so does what a shared link shows (see Sharing). Clients put the credentials in the server URL,
`https://user:password@host`.

## Sharing

An album (release group), a track (recording) or a playlist can be shared by a link,
`<EP_PUBLIC_URL>/share/<album|track|playlist>/<id>`, which the app copies from `GET
/share-links/{kind}/{id}`. Anyone with it can play and download, without credentials and
without a token: the ID is the secret. The page (`share/`, a Next.js app exported as
static files, built into the image) reads the public API under `/api/share/`
(`ep/api/share.py`: what the share shows, its tracks' audio, covers, a ZIP of its tracks);
nothing else is reached from it. Both carry `X-Robots-Tag: noindex`. To work on the page:
`cd share && npm install && npm run dev` (it proxies `/api` to `localhost:8000`);
`npm run build` writes `share/out`, which the server serves.

## Subsonic API

`/subsonic` serves the Subsonic API (1.16.1, OpenSubsonic extensions `formPost` and
`transcodeOffset`) for players such as Symfonium: give them
`https://ep.tail7fdb23.ts.net/subsonic` as the server, and as username and password
those of `EP_AUTH_USERNAME` and `EP_AUTH_PASSWORD` (any when they are not set; see
Authentication). It is outside the OpenAPI
document and changes nothing for the app.

- Music folders **Library** and **Radio**. Library: a release group with a playable
  track is an album, an artist's loose recordings are a "Loose tracks" album;
  radio-only recordings are left out, as in the app, except those a playlist holds
  (itself or through a matched radio entry), so that players keep them in playlists:
  they play as excerpts cut out of the episode, and their radio-only album shows only
  them. Radio: a show is an artist, an episode with audio an album with one song, the
  whole episode.
- Playlists: an item is the song players synced (a matched radio entry is its
  recording's track, and plays as the recording does: a library file if there is one);
  saving a playlist from a player keeps the items it already had (a radio entry stays
  one in the app).
- Ids name what they are: `ar-`/`rs-` artist/show, `al-`/`la-`/`re-` release
  group/loose tracks/episode, `tr-` track, `rc-` recording, `es-` whole episode, `rt-`
  radio entry, `pl-` playlist, then the row's UUID.
- Streams: a whole file as it is (HTTP Range); a time range of a file (single-file
  albums, radio entries) or `timeOffset` is cut by ffmpeg **without re-encoding** into
  MP3, ADTS, Ogg (FLAC, Opus, Vorbis) or Matroska. Nothing is transcoded: `format` and
  `maxBitRate` are ignored.
- Notes are read-only text: an artist's as its biography, a release group's as album
  notes, a recording's as its songs' `comment`; shows and episodes add the station's
  description. Playlists can be read, created, changed and deleted.
- Stars, ratings, scrobbles and the play queue are accepted and not stored; genres,
  lyrics, podcasts, shares and internet radio are empty.

## Demo data

```sh
uv run python -m ep.seed --database-url postgresql+psycopg://ep:ep@localhost:5432/ep_demo \
    --library-dir /tmp/ep-demo/library      # the database must exist and be empty
```

`ep/seed.py` writes a small fixed library with generated audio and covers (what is in it,
and what it refuses to touch, is in its docstring). It prints the `EP_REPOSITORIES` to run the
server with. Run no worker against it (the demo jobs are rows
only). `tests/test_seed.py` seeds a scratch database.

A private seeded backend (own database container and ports, nothing under `~/Music`),
e.g. for the app's UI tests; from `server/`:

```sh
D=$(mktemp -d)
docker run -d --rm --name ep-harness-db -e POSTGRES_USER=ep -e POSTGRES_PASSWORD=ep \
    -e POSTGRES_DB=ep -p 127.0.0.1:55432:5432 postgres:18
until docker exec ep-harness-db pg_isready -q -h 127.0.0.1 -U ep -d ep; do sleep 1; done
uv run python -m ep.seed --database-url postgresql+psycopg://ep:ep@127.0.0.1:55432/ep \
    --library-dir "$D/library" --watch-dir "$D/watch"
EP_DATABASE_URL=postgresql+psycopg://ep:ep@127.0.0.1:55432/ep \
    EP_REPOSITORIES="<what the seed printed>" \
    uv run uvicorn ep.main:app --host 127.0.0.1 --port 18000
docker rm -f ep-harness-db && rm -rf "$D"     # tear down
```

## Module map

Where the details live: each module's docstring says what it does and which endpoints it
serves; `uv run python -m ep.openapi` documents the API itself (`openapi.json`).

| Where | What |
|---|---|
| `ep/main.py`, `settings.py`, `db.py`, `auth.py` | app, settings, sessions (the database layer is synchronous), optional HTTP Basic auth |
| `ep/models/` | SQLModel tables: `catalogue` (simplified MusicBrainz), `source`, `radio`, `notes`, `playlist`, `operations` (import jobs, repository state) |
| `ep/api/` | one router per resource; shared pieces in `deps`, `errors`, `inputs`, `entities`, `schemas` and `reads/` (response builders) |
| `ep/urls.py`, `playback.py`, `probe.py`, `repositories.py`, `covers.py` | what a URL is (sites, kinds of page, the import for them), how sources play, reading audio files, repositories and `ep://` URIs (which files may be read), cover images |
| `ep/matching/` | normalisation (`normalize`, with its SQL twin), matching against the library (`match`), autocomplete search (`search`), trigram SQL (`sql`) |
| `ep/metadata/` | clients: `musicbrainz`, `listenbrainz`, `discogs`, `acoustid`, `wikidata`, `bandcamp`, `nts`, `ytdlp`, `web`; `popularity`: what decides between candidates nothing else tells apart (a song's recordings by listeners; a release group's release by listeners and Discogs collections), for searches and every importer |
| `ep/fingerprint.py` | Chromaprint fingerprints of a window of an audio file (`ffmpeg` and `fpcalc`), for AcoustID lookups of radio slices |
| `ep/importers/` | import kinds (`folder`, `bandcamp`, `youtube`, `nts` with `radio_albums`, `musicbrainz`), `resolve` (release lookup), `recordings` (recording lookup by text, ISRC, MBID and fingerprint), `fingerprints` (AcoustID), `albums` and `mb_releases` (a recording's album, other pressings and editions), `proposal` (the review UI's contract) and `framework/` (the pipeline shared by all, its state machine) |
| `ep/jobs/` | Procrastinate queue (`queue`, `tasks`), `worker` (queue worker and watcher), `watcher` |
| `ep/subsonic/` | the Subsonic API for players (`/subsonic`, see "Subsonic API"): `protocol` (parameters, envelope, ids), `library` (the catalogue and radio as artists, albums, songs), `media` and `stream` (streams, cuts, covers), `playlists`, `router` (the methods) |
| `ep/relocate.py` | moving a managed file to where an import would put it now, from the catalogue, and rewriting what names it (`POST /sources/{id}/move`) |
| `ep/radio.py`, `radio_entries.py`, `match_review.py`, `recordings.py`, `playlists.py`, `notes/`, `credits.py`, `external_ids.py`, `entities.py`, `service_links.py` | domain logic outside the API: radio-only rows and episode deletion, tracklist entries written by hand, the review queue of MusicBrainz candidates (`/match-review`; nothing feeds it now: radio gives up instead, album imports are to), merging two recordings that are the same, playlist items, notes, links and tags, artist credits, external IDs, entity lookup by MBID or ID, links to other services |
| `ep/seed.py`, `scripts/bench_matching.py` | demo library; matcher and search benchmark |
| `alembic/` | migrations (Procrastinate's schema is a frozen copy in `alembic/procrastinate/`) |

## Tests

Testing policy: each feature gets its happy path and its most important failure cases,
not every edge case. Always kept: guards against false auto-matches, the
never-modify and path-confinement checks, notes surviving deletes, query counts, the
OpenAPI staleness test and the Python/SQL normaliser agreement. Prefer extending an
existing test over a new one that builds the same data again.

Tests run against a real Postgres: the `db` service must be up. The test session drops
and recreates the `ep_test` database, migrates it to head, and wraps each test in a
transaction that is rolled back. The job queue is Procrastinate's in-memory connector
(`job_queue` fixture); `tests.imports.run_queued` runs queued jobs as the worker would.
Audio fixtures are generated with `ffmpeg` (must be on
the `PATH`) into temp dirs; the managed library is a temp dir too.

```sh
cd server
uv sync
docker compose up -d db
uv run pytest                     # network tests are deselected by default
uv run pytest -m network          # opt-in: tests that hit the network or download audio
```

Inside the container instead: `docker compose run --rm -e EP_RUN_WORKER=0 api pytest`
(the test client's start-up runs the lifespan, which would otherwise start the real
import worker against the real database).

Fixtures: MusicBrainz responses are real ones in `tests/fixtures/musicbrainz/`, served by
`tests/mock_musicbrainz.py`; Bandcamp pages (`tests/fixtures/bandcamp/`) and yt-dlp output
(`tests/fixtures/ytdlp/`) are served by the fakes in `tests/fakes.py` (fake downloads are
generated silent files); NTS responses (`tests/fixtures/nts/`) by `tests.fakes.nts_transport`,
Mixcloud ones (`tests/fixtures/mixcloud/`) by `tests.fakes.mixcloud_transport`;
AcoustID lookups (`tests/fixtures/acoustid/`) by `tests/mock_acoustid.py`, which also fakes
`fpcalc` (`tests/test_fingerprint.py` runs the real one, marked `network`); ListenBrainz
counts (`tests/fixtures/musicbrainz/listenbrainz_*`) and Discogs answers
(`tests/fixtures/discogs/`) by `MockListenBrainz` and `MockDiscogs` in
`tests/mock_musicbrainz.py`. Tests run without popularity (the `client` fixture has no
ListenBrainz, jobs `NO_POPULARITY`) unless they ask for it.

## Lint, types, hooks

```sh
uv run ruff check --fix . && uv run ruff format . && uv run ty check
```

prek hooks: run from the **repo root** so both the root and the `server/` project run:

```sh
uv run --project server prek install          # once: installs the git pre-commit hook
uv run --project server prek run --all-files
```
