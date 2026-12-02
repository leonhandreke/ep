# Plan: radio entries whose album is in the library from another pressing

Status: implemented 2026-12-02 (not deployed): step 1 one release per release group
and job (2994062), step 2 the same song on the library's or the job's pressing
(26a025d), step 3 merging a loose duplicate into the library recording, plus
`ep.recordings.merge_recordings` and `POST /recordings/{id}/merge-into/{other_id}`
(2ca6f55), step 4 a library album without files follows another edition with all its
tracks (6ff516d). Changed by the user's decision (dd269ba): the uncertain cases do not go
to the review queue but give up, the outcome and detail saying why (several or unsure
same-song tracks; duplicates that both have files, never merged automatically; an
edition the album cannot follow). Left open: the job picks the release of the first
entry found on a release group (and switches only to a superset edition), not the one
with the most of the job's recordings; the Aguirre case has no fixtures; the app has
no UI for the merge endpoint; notes re-saved after a merge keep links by the merged
recording's old ID only where reads fall back on the saved target.
Written 2026-12-02 for a future agent. Read `server/README.md`
and the module docstring of `server/ep/importers/radio_albums.py` first. This plan
turns into importer behaviour the fixes that were made by hand on production on
2026-12-02. Related plans: `docs/plans/match-review-queue.md` (where the uncertain
cases go) and `docs/plans/acoustid-fingerprinting.md`.

## What went wrong (production evidence)

Re-importing 11 NTS episodes logged six "album … left out" warnings from
`add_albums` (`ReleaseConflict` / `RecordingConflict` from
`ep.importers.musicbrainz.import_release`). Three different problems:

### A. One job picks two pressings of the same release group

The Jack Rollo episode (job `f9faa3c7`, first run 2026-12-01 20:25) has eight
Popol Vuh entries:

- Entry 5 "Hosianna - Mantra" found release `94f40af7` of *Hosianna Mantra*.
- Entry 14 "Ah!" came with an NTS-given MBID (`bcbd0243`) of a recording on
  another release of the same release group.
- `add_albums` imported the first release, then the second raised
  `ReleaseConflict` ("already imported from release 94f40af7, not 9202a276").
- The same happened to *Aguirre* and, twice, to *Die Nacht der Seele: Tantric
  Songs*.

`pick_release` already refuses another pressing of a release group in the library
(`usable`), but only against `_library_releases`, which is read once when the job
starts. Albums chosen in the same job aren't in it.

On a re-run the album is in the library, so `pick_release` finds no usable
release. The entry ends as `no_album`: "by MBID: Ah! (…), on no release to add".
That is still wrong, because the song is on the library album, only as another
MusicBrainz recording.

### B. The entry's recording is a duplicate of a library recording

Two cases:

- Detente "millencollin": loose recording `4a4fbc27` with two radio slices.
- Jane Evans "O Gymru": loose recording `7683abba`.

An earlier import had made each a recording of its own, text-matched with no
MBID. The re-run's lookup found MBIDs that belong to *other* library recordings
(`d70ec2d3`, `647aee3e`), which are tracks of an album but have no audio.
`import_release` raised `RecordingConflict` ("recording 13a5… is already in the
library as d70ec2d3, not 4a4fbc27").

### C. The recording is only on another edition of the library album

Popol Vuh "Im Garten der Gemeinschaft" (MBID `9f9e0d77`) is track 15, a bonus
track, of the 2012 Japanese reissue (`e037f469`) of *Tantric Songs*. The library's
album was imported from the original 11-track release `2a91539c`. The reissue has
the *same* recordings as tracks 1–11, plus four bonus tracks.

## What was done by hand

All through the API:

- **A:** each entry was re-pointed with `PATCH /radio/episode-tracks/{id}`
  (`recording_id`) to the library album's track of the same song, matched by title
  and length:
  - "Ah!" → *Hosianna Mantra* track 1;
  - "Morgengruss II" → *Aguirre* track 2 "Morgengruß II";
  - "Wo Bist Du, Der Du Überwunden Hast?" → *Tantric Songs* track 4
    "Wo bist Du… / Gesegnet Du…" (342 s on the album; 370 s played).

  The slice follows the re-point, and the emptied loose recording is removed by the
  server.
- **B:** the same re-point, to the library recording with the MBID.
- **C:** `PATCH /release-groups/{id}` set `release_mbid` to the reissue, then
  `POST /musicbrainz/import` of the reissue added tracks 12–15 and reused the loose
  recording, which has the MBID, as track 15.

## Changes to make

### 1. One release per release group per job (fixes A at its source)

Before `add_albums` imports anything, group the albums found by MusicBrainz release
group:

- If the release group is in the library, use the library's release (as
  `pick_release` does), then step 2 for each entry.
- If several entries of the job found *different releases of a release group not in
  the library yet*, choose one release for all of them: the one that has the most of
  their recordings, ties by `pick_release`'s order. Entries whose recording isn't on
  the chosen release go through step 2 against it.

Simplest place: a pass at the end of `find_albums`, over the `IncomingRadioAlbum`s,
or `AlbumFinder` keeping the releases chosen so far in the job as if they were in
the library (`library_releases`). The second option also makes a later entry prefer
the release an earlier entry chose.

### 2. Same song on the release the library uses (fixes A on re-runs)

When an entry's recording (MBID known) isn't on the release that the library or
the job uses for its release group, look for "the same song" among that release's
tracks:

- **Strong signal:** the two MusicBrainz recordings are linked to the same *work*
  (`inc=work-rels` on the recording lookup and on the release's recordings,
  `recording-level-rels+work-rels`). Remasters and reissues of a song share its
  work.
- **Otherwise:** a title fit (`_fit` at `AUTO_MATCH_SCORE`, numbers equal),
  artists overlapping, and lengths within ~15 s.
- **Medleys:** "Wo bist Du…" vs "Wo bist Du… / Gesegnet Du…" fits only partly.
  Accept a title that is the first part of a "A / B" track only with a length
  match. Otherwise it goes to the review queue.

A single match makes the entry's recording that track's recording:

- a new entry: prematched/`ExistingTarget` to the library recording;
- an existing loose recording: re-point the episode track, as
  `PATCH /radio/episode-tracks/{id}` does (reuse that code, `ep.radio`).

Several matches, or only a weak one, become a review-queue candidate. Store the
outcome ("on the library album as another recording of the same work", or similar)
in `musicbrainz_lookup` / `musicbrainz_lookup_detail`.

### 3. The MBID belongs to another library recording (fixes B)

In `add_albums`, before `import_release`, or in matching:

- **The found MBID is on a library recording R and the entry's recording L has no
  MBID:** move the entry to R. L's radio slices go to R, L's other sources go to R
  too, and L is deleted when nothing refers to it any more. That is the same as the
  manual re-point, but it also has to cover playlist items and notes/links pointing
  at L. Check `ep.radio` and the playlist code for what refers to a recording.

  Do this only when R has no audio of its own, or both are clearly the same song
  (the MBID says so). Merging two recordings that both have files is a bigger
  decision: send it to the review queue instead.
- **L already has a different MBID:** don't merge; log it and send it to the review
  queue.

A general "merge recordings" service function (and possibly an API endpoint,
`POST /recordings/{id}/merge-into/{other}`) is worth adding, since the app will want
it too.

### 4. The recording is only on another edition (fixes C)

When the entry's recording is on release Y of a release group whose library album
is from release X, and step 2 finds no same-song track on X: switch the library
album to Y automatically only if **all** of these hold:

- Y contains every recording of X: same MBIDs, so no track of the library album
  changes;
- Y is official, of the same release group, and not live or a DJ mix;
- the library album's tracks are exactly X's (nobody edited the tracklist by hand:
  compare positions and MBIDs).

Then do what was done by hand: set `release_mbid` to Y and run `import_release`
for Y, which only adds the missing tracks. Otherwise (Y lacks some of X's
recordings, or the album was edited), go to the review queue with "only on
<release Y>, a different edition".

Log every switch prominently ("album 'Tantric Songs' now follows the 2012 JP
reissue: 4 bonus tracks added").

## Tests

Use real MusicBrainz fixtures: record the Popol Vuh releases named above, gently.
`tests/mock_musicbrainz.py` serves them.

- A: one job with entries on two releases of one group → one album, every entry a
  track of it; a re-run of a job with the album from release X → the entry from
  release Y lands on X's track of the same work.
- The medley case: a length match is accepted, a mismatch goes to review.
- B: a loose recording without an MBID, plus a library recording with the found
  MBID → merged. The slice, playlist items and links follow, and the loose
  recording is gone. Both recordings having files → review, not merged.
- C: a superset reissue → switched, 4 tracks added, existing tracks unchanged. A
  non-superset or hand-edited album → review.
- No regressions in `test_radio_albums.py` / `test_import_nts.py`.

## Open questions for the user

- Step 4 changes which edition an album follows without asking. That's fine for
  radio-only albums (no files), but for albums with files should it always go to
  review? Suggestion: automatic only when the album has no file sources; otherwise
  review.
- Merging recordings that both have files (step 3): never automatic?
