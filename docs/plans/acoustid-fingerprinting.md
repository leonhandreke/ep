# Plan: identify radio tracks by audio fingerprint (AcoustID)

Status: implemented 2026-12-02 (d396946: `ep.fingerprint` windows and `fpcalc`,
`ep.metadata.acoustid` client, settings `EP_ACOUSTID_API_KEY`/`EP_ACOUSTID_USER_KEY`,
Dockerfile; 312dc33: the candidate source in `AlbumFinder` after the MBID, outcome
`fingerprint_mismatch`, the episode downloaded while building via
`framework.download_early`, backfill by retry). Thresholds as below (0.8, text fit 60),
not tuned yet. Windows changed after the first production run (66 unmatched entries
fingerprinted, 0 matches): AcoustID matches a lookup against the start of each
recording, so a window now starts at the slice's start (2 minutes at most); on 10
production entries with known recordings the old window (60 s from 30 s in) matched
none, the new one 3 (scores 0.86-0.88, a 4th at 0.79). Left: tuning the thresholds on
production; re-recording `tests/fixtures/acoustid/lookup_*.json` as real responses (hand
made: the key at hand was refused); storing the fingerprint (`source.meta`); the review
queue for `fingerprint_mismatch` (match-review-queue.md); folder imports. Read
`server/README.md` and the module docstring of `server/ep/importers/radio_albums.py`
first.

## Why

Radio tracklist entries (NTS) are matched to MusicBrainz by text only
(`AlbumFinder` in `ep/importers/radio_albums.py`). A dry run over the 206 loose radio
recordings without an MBID on production (2026-12-01) found:

- 93 entries with no search hit at all. About 30 of them were the query being too
  strict, fixed since (several artists in one string, "The" prefixes, non-Latin
  credits such as Hiroshi Yoshimura = 吉村弘, "(feat. X)" in titles). Most of the
  rest are tracks the station spelled differently from MusicBrainz, translated
  titles (Joe Hisaishi "Sea Of Corruption"), or ones MusicBrainz lacks.
- Text can't tell a song's studio, live and remastered recordings apart. Ranking
  by release type helps (Joni Mitchell "All I Want"), but it is still a guess.

Every radio entry with a time range is a slice of a real audio file on disk (a
`source` of kind `slice` with `parent_id` → the episode file, `start_ms`/`end_ms`).
A fingerprint of the slice identifies the *recording* whatever the station wrote,
and AcoustID gives MusicBrainz recording IDs directly.

## What

1. **Fingerprint:** compute a Chromaprint fingerprint of a window inside each radio
   slice. Use `fpcalc` (Chromaprint; Debian package `libchromaprint-tools`) with
   `-length`, fed by `ffmpeg` cutting the window. Window: from the slice's start, 2
   minutes at most (AcoustID matches from the start of a recording; a window from the
   middle of the song, as first planned to skip talk-over, matches nothing). Slices
   whose offset is an estimate (`offset_is_estimate`) also get a window from 15 s in.
2. **Look up:** `https://api.acoustid.org/v2/lookup` with `client=<key>`,
   `meta=recordings+releasegroups+compress`, `duration`, `fingerprint`. Rate limit:
   3 requests/s. Results are `[{score, recordings: [{id, title, artists, duration,
   releasegroups}]}]`.
3. **Decide:**
   - A result with score ≥ a threshold (start at 0.8; tune on production data) whose
     recordings' title/artist also fit the station's text (`_fit` from
     radio_albums, at a *lower* bar than text-only matching): accept, with the
     highest confidence.
   - A strong AcoustID match that contradicts the text (different artist): don't
     auto-accept. Record it as a candidate for the review queue
     (`docs/plans/match-review-queue.md`).
   - Several recordings under one AcoustID result (common: remasters): rank them
     with the existing `_rank` (studio release first), then `pick_release` for the
     album, as now.
4. **Where:** a new candidate source in `AlbumFinder._recordings`, tried after a given
   MBID and before the ISRC lookup and the text searches. It is cheap: one AcoustID
   request, no MusicBrainz requests until a release is needed. The fingerprinting
   runs while building the import, since it needs the downloaded episode file.
   Check how slices are made in `ep/importers/nts.py` and where the episode file is
   available then.
5. **Store:** the outcome in the existing `radio_episode_track.musicbrainz_lookup` /
   `musicbrainz_lookup_detail` (add a way of saying "by fingerprint, score 0.93").
   Optionally store the fingerprint itself (e.g. a `source.meta` key) so a later
   re-lookup doesn't need the file again.
6. **Backfill:** a re-import (`POST /imports/{id}/retry`) of an NTS job must use it
   for entries already in the library, so production's existing episodes benefit.

## Settings and deployment

- `EP_ACOUSTID_API_KEY` (new `acoustid_api_key: str | None` in `ep/settings.py`).
  Unset means the feature is off, quietly; tests run without it.
- The key is on the laptop in `~/Development/infra/ep/.env`, which is git-ignored
  (never commit it, and never put it in the ep repo). Compose reads `.env` for
  substitution, so in `~/Development/infra/ep/docker-compose.yml` the `api` service
  gets `EP_ACOUSTID_API_KEY: ${EP_ACOUSTID_API_KEY}`. Deploy as in
  `CLAUDE.local.md`.
- `Dockerfile`: add `libchromaprint-tools` next to `ffmpeg`.

## Tests

- Real AcoustID responses as fixtures (record a few with the key, gently), served by a
  mock transport, like `tests/mock_musicbrainz.py`.
- Generated audio can't be fingerprinted against AcoustID. Unit-test the window
  choice and the `fpcalc` invocation (that it is called with a window inside the
  slice) with a fake `fpcalc` result. Run the real binary in one network-marked test.
- Cases: a fingerprint match that agrees with the text; one that contradicts it
  (not accepted); no result; AcoustID down (retry like MusicBrainz, see
  `ep/metadata/web.py` retries); the feature off without a key.

## Open questions for the user

- Threshold values after a dry run on production: run the matcher read-only over
  the radio slices first and report, like the 2026-12-01 analysis did.
- Whether to also fingerprint folder imports' files that MusicBrainz didn't match.
