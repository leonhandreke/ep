# Plan: a review queue for MusicBrainz near misses

Status: implemented 2026-12-02 (7e75e96: server, table `match_candidate` (migration 0018),
candidates from `AlbumFinder.lookup`, `ep.match_review`, `GET`/`POST /match-review`, the
count in `GET /imports/summary` as `match_review`; 114e1e3: the app's match review sheet,
⌥⇧⌘I and the import sheet's "N matches to review"). Decided by the user: radio entries
only; accepting adds the album as an auto-match does, with `album: false` to only set the
recording; no learned aliases. Candidates are also library recordings/tracks
(`recording_id`, `track_id`; accept re-points the entry) for
`radio-albums-other-pressing.md`, whose new reasons need no migration (VARCHAR) and decode
in the app (open enums). Left: existing episodes get candidates only when imported again
(`POST /imports/{id}/retry`); `CANDIDATE_SCORE` (60) and `MAX_CANDIDATES` (5) untuned on
production data; the app view was built and unit-tested but not looked at (no seeded
backend has candidates); no toolbar badge for matches (the count is on the import sheet's
button and in the Import button's VoiceOver label); folder/Bandcamp/YouTube loose tracks.
Changed 2026-12-02 by the user's decision: radio does not feed the queue any more. A
radio entry the importer cannot match surely is left unmatched, its
`musicbrainz_lookup`/`_detail` saying why, and importing an episode again drops the open
candidates earlier imports stored (decided ones stay, and so do their effects). The
queue, its table, API and the app's sheet stay: they are meant for album imports,
which do not feed it yet.
Written 2026-12-02 for a future agent; read `server/README.md`,
`app/README.md` and the module docstring of `server/ep/importers/radio_albums.py`
first. Out of scope, on purpose: learning aliases from accepted matches.

## Why

The importer links a radio entry to MusicBrainz only when it is sure
(`AlbumFinder` in `ep/importers/radio_albums.py`). That is right, since false
auto-matches are the worse failure. But today the near misses vanish: the only
trace is the stored outcome (`radio_episode_track.musicbrainz_lookup`, e.g.
`rejected` with counts per reason, or `no_album`). Typical near misses from the
2026-12-01 analysis:

- a title/artist match at score 100 rejected for another reason (duration, numbers);
- the only fitting hit is on a DJ mix, live album or Various Artists compilation, so
  no album and no MBID are stored;
- several recordings fit equally, so `_identifies` refuses to pick one;
- a title-only hit with an artist fit just under `STRONG_ARTIST_SCORE`;
- later, an AcoustID fingerprint match that disagrees with the station's text
  (`docs/plans/acoustid-fingerprinting.md`).

A human can decide each of these in seconds, given the candidates side by side.

## What

### Server

1. **Keep the candidates.** When a lookup ends without a confident match but had
   plausible hits, store up to ~5 candidates with what is needed to show and decide
   them:
   - recording MBID, title, artist credit, length;
   - the release `pick_release` would add (if any), with type and date;
   - why it wasn't accepted, as a machine-readable reason and text;
   - the search that found it.

   Where to store: a new table (e.g. `match_candidate`: id, `episode_track_id` FK
   with cascade, rank, the fields above, created_at) or JSON on
   `radio_episode_track`. A table is easier to query and to clear. Follow the
   alembic conventions in `server/alembic/`.
2. **API:**
   - `GET /match-review` (paged): entries with open candidates, newest episode
     first, each with the station's text, the episode, the time in the episode (so
     the app can play it) and its candidates.
   - `POST /match-review/{episode_track_id}` with one of:
     - `accept` + candidate id: set the recording's MBID; add the album the way
       `add_albums` does (`import_release` with the recording prematched) unless
       told not to; fetch the cover via `fetch_image`.
     - `reject`: no candidate is right. Remember this so later lookups don't offer
       the same candidates again; a later lookup may still find new ones.
     - `search`: free text, returns new candidates (MusicBrainz recording search,
       scored with `_fit`).

     Accept and reject set the stored outcome (`musicbrainz_lookup`) to say a human
     decided.
   - A count for the sidebar badge (or include it in an existing status endpoint).
3. **Reuse, don't duplicate:** accepting must go through the same code paths as the
   importer (`import_release`, `RecordingConflict`/`ReleaseConflict` handling, the
   radio-only rules in `ep.radio`). Factor those out of `add_albums` if needed.
4. **Re-imports:** a retried NTS import must keep human decisions. An accepted entry
   is in the library and skipped (`in_library`); a rejected one keeps its
   rejection.

### App (SwiftUI, `app/EP/`)

- A "Review matches" view next to the import inbox (`app/EP/Import/`), with the
  sidebar count. Per entry: station text, episode, a play button for the slice,
  candidates as rows (title, artist, album, year, length, the reason it wasn't
  auto-accepted), and actions accept / none of these / search.
- Keyboard-first like the rest of the app (↑↓, Return to accept the first
  candidate, ⌫ for "none of these").
- Regenerate the client after the API change (`app/scripts/generate-api.sh`), then
  `app/scripts/build.sh`, `app/scripts/test.sh` and `swift format lint --strict`.

## Tests

- Server: candidates are stored for each near-miss kind above. Use real MusicBrainz
  fixtures, several of which already exist from the matching work in
  `tests/fixtures/musicbrainz/` (Area "Green Light", Popol Vuh, Dolly Collins, Joni
  Mitchell).
- Accept adds MBID, album and cover; reject keeps the same candidates from coming
  back on re-import; a re-import keeps the decisions; there is no candidate for
  confident matches.
- App: view model tests in the style of the existing `ImportTests`.

## Open questions for the user

- Should folder imports' and Bandcamp/YouTube loose tracks feed the same queue, or
  radio only at first? Suggest radio first.
- Should accepting also add the whole album as radio-only rows (as auto-matches do),
  or only set the MBID? Suggest the same as auto-matches, with an option.
