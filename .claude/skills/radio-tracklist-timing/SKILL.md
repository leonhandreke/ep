---
name: radio-tracklist-timing
description: Put start times on a radio episode's / DJ mix's tracklist (e.g. a screenshot or text list, no timestamps) by detecting the track changes in the audio and reading what the host says (whisper), without fingerprint databases (most tracks are unreleased) — then optionally write it as the episode's tracklist in EP.
---

# Timing a tracklist from the audio

Input: the episode audio and an ordered tracklist without times. Output: a start time per
entry with a confidence and the evidence. Assume no fingerprint lookup works.

## 1. Get the audio

The file is in the library (`radio_episode.source_id` → `source.uri`, `ep://library/...`
= the managed repository on the server, see `CLAUDE.local.md`); `scp` it into the
scratchpad. Decode once: 16 kHz mono WAV for whisper, 22 kHz mono for analysis.

## 2. Transcribe (the strongest evidence)

`uv run --with mlx-whisper` (Apple silicon), model `mlx-community/whisper-large-v3-turbo`,
`condition_on_previous_text=False` (else it loops on music). ~20x realtime on an M1 after
the model loads; run it in the background meanwhile. Print `mm:ss text` per segment and
read all of it. What it gives:

- lyrics → which track is playing (search them mentally against the tracklist titles);
- the host naming tracks/artists ("new music from X", "this one is called Y"); usually
  within ±30 s of that track's start, either just before or just after;
- station jingles / show IDs ("Kiosk Radio", "This is <show>…"): dropped at transitions;
- ignore "Thank you." and garbage lines (whisper's hallucinations over instrumentals).

## 3. Change points from the audio

With librosa: per-second MFCC + chroma + tempogram, z-scored and smoothed; a novelty
curve (mean within-window similarity minus cross similarity, windows ~30 s and ~60 s);
`find_peaks(distance=60 s)`. Expect ~2x as many peaks as tracks: they are candidates.
Also print, per 15 s, tempo, estimated key (Krumhansl profiles on chroma) and RMS: a key
change that persists marks a new track; near-silence marks a gap or a breakdown.

## 4. Assign

Walk the tracklist in order; it is the ground truth for order and count.

1. Anchor every entry the transcript identifies (lyrics, names) to the nearest strong
   peak / key change.
2. Fill the gaps between anchors: k tracks between two anchors need k change points
   there; prefer strong peaks, persistent key changes, jingles.
3. Still ambiguous (instrumental runs, long blends): a self-similarity matrix of 40 s
   blocks (mean MFCC + chroma + spectral contrast, centred, cosine) over the region; the
   blocks form squares, one per track. Count squares against the tracks left.
4. A start time = where the new track takes over (novelty peak); the mix-in begins
   15-60 s earlier. Short plays exist (a track can be ~1.5 min in a blend).

Write a TSV: position, start, artist, title, confidence (high = transcript-anchored,
medium = clear key/sound change, low = guessed among candidates), evidence. Tell the user
which ones to check by ear.

## 5. Writing it to EP (only after the user says yes; dump the DB first)

- Recordings: `GET /musicbrainz/tracks?q=<artist title>`, cleaning file-name junk from
  titles; check artist, title *and version* (a remix is not the original).
- Unreleased: `GET /musicbrainz/search?type=artist&q=...`; take only unambiguous artists
  (watch disambiguations); credit just the found ones when some are missing.
- `POST /radio/episodes/{id}/tracks` per entry in order: `artist_text`/`title_text` as
  on the tracklist, `start_ms`, `end_ms` = next start (last: null),
  `offset_is_estimate: true`, and either `recording_mbid` + `release_mbid`, or
  `artist_mbids: [{mbid, join_phrase}]`, or nothing. Entries made this way survive
  re-imports (`added_by_hand`).
