# Plan: the radio recording and album lookup for every importer

Status: implemented 2026-12-05 (chapters 0-5 below, one commit each). Read the module
docstrings of `server/ep/importers/recordings.py`, `albums.py` and `radio_albums.py`
first. Left: thresholds not tuned on production; the fingerprint fixtures are made by
hand (`tests/mock_acoustid.py`).

## Why

`ep/importers/radio_albums.py` (NTS) had grown the best recording lookup in EP: the
given MBID checked against the text, AcoustID fingerprints, ISRCs, searches with
variants (featured artists, "A & B", a leading "The", artist aliases such as
吉村弘), ranking (studio releases first, live and DJ mixes last), the exact-text
rule; and the album logic: `pick_release`, another pressing of a library album
(`same_song`), another edition (`edition_problem`), merged MBIDs. The other importers
resolve whole releases (`resolve.py`) and identify a single recording (a YouTube video)
with one search and an "exactly one hit" rule.

## Code organization

| Module | What |
|---|---|
| `mb_releases.py` | which kind a MusicBrainz release is (studio, own compilation), `pick_release`, labels |
| `fingerprints.py` | `Fingerprints`: AcoustID lookups of an `AudioSlice` (a time range of a medium: a radio entry's slice or a whole file) |
| `recordings.py` | `RecordingQuery` (artist and title text, ISRCs, played or file length, audio), `RecordingFinder` (MBID check, fingerprint, ISRC, searches), `measure`, `Tally` |
| `albums.py` | `AlbumFinder` (a `RecordingFinder` and the album placement: `pick_release`, other pressing, same song, other edition, `prefer`), `same_song`, `edition_problem`, `library_edition_problem`, `follow_edition` |
| `radio_albums.py` | NTS only: `find_albums`, `add_albums`, merged and replaced MBIDs of entries, library duplicates, covers; `entry_query` makes the query of an entry |

Dependencies go one way: `mb_releases`, `fingerprints` ← `recordings` ← `albums` ←
`radio_albums`, the importers and `framework/match.py`.

## Chapters (each its own commit)

0. Split `radio_albums.py` into the modules above; radio behaviour unchanged.
1. YouTube loose track: `RecordingFinder` instead of one search. Its length is the
   file's (`RecordingQuery.length_ms`): sure only within `DURATION_TOLERANCE_MS`, as
   before; hits that miss it stay candidates of the `uncertain_metadata` issue.
2. Merged recording MBIDs in the framework, for every importer: only tracks with an
   MBID the library does not have and not on a resolved MusicBrainz release (whose
   lookup gives current MBIDs already).
3. Another pressing in the framework (`_release_conflict`): decided by the user
   (2026-12-04): if the incoming release B has all of the library album's release A
   tracks at their positions (`edition_problem`) and the library album is unedited and
   has no files (`library_edition_problem`, e.g. radio-only from NTS), the album
   follows B and gets the files, logged. Otherwise the `release_conflict` issue as
   before, but "add to the library album" pairs the files with its tracks by
   `same_song` (same work, else title and length) before position and text.
4. YouTube loose track → album: decided by the user: automatically, when the recording
   is sure (or picked by the user in the issue) and `pick_release` finds its album (the
   same rule as radio): a one-track
   MusicBrainz release (`import_release` adds the whole album; the other tracks have no
   file). Cover from the Cover Art Archive, not the thumbnail. Other pressings as
   radio: the library album's track that is the same song.
5. Fingerprints for folder and YouTube, only as a fallback (decided by the user):
   folder albums the tags and search did not resolve (each file fingerprinted, the
   release most of their recordings are on tried, its tracks must still fit); a
   YouTube video whose text lookup finds no sure recording (downloaded early,
   `download_early`). For a file, a fingerprint matching several recordings (the same
   audio on an album and a compilation) takes the one that ranks above all others
   (`_fingerprint_rank`'s tier: studio before compilation before the rest); radio keeps
   "the only one".
