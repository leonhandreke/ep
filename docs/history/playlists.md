> Historical: the plan this stage was built from (done 2026-11-28, see git log). The code and READMEs are the current reference.

# Playlists

Minimal playlists: a name and an ordered list of items. No images, descriptions, folders,
smart playlists or sharing.

## Model (server)

Two tables (migration 0014):

- `playlist`: `name` (non-empty text, not unique), `Base` columns (id, created/updated).
- `playlist_item`: `playlist_id` (FK, `ON DELETE CASCADE`), `position` (0-based, unique per
  playlist, deferrable so reorders can swap), and **exactly one** of
  - `recording_id` (FK recording, `ON DELETE CASCADE`): a library track. Plays the way the
    recording plays (its playability). Optional `track_id` (FK track, `ON DELETE SET NULL`):
    the album it was added from, for the cover and album name only; it must be a track of
    that recording.
  - `episode_track_id` (FK radio_episode_track, `ON DELETE CASCADE`): a track of a radio
    episode's tracklist. Plays only that track's slice of the episode file, whether or not the
    track is matched to a recording.

  A check constraint enforces exactly one of `recording_id` / `episode_track_id`. The same thing
  may appear in a playlist more than once.

Things a playlist item points at can disappear (recording deleted, radio-only recording
garbage-collected by `ep.radio.delete_unused_recordings`, episode deleted or re-imported):
the item goes with it (cascade). Positions may then have gaps; reads order by position and
renumber on the next write.

## API (server)

Tag `playlists`. Lists are small: `GET /playlists` is not paged.

| Call | Body / query | Returns |
|---|---|---|
| `GET /playlists` | `recording_id`, `episode_track_id` (optional filters: playlists containing it) | `[PlaylistRead]`, ordered by name (case-insensitive), id |
| `POST /playlists` | `PlaylistCreate {name}` | 201 `PlaylistRead` |
| `GET /playlists/{id}` | | `PlaylistDetail` |
| `PATCH /playlists/{id}` | `PlaylistUpdate {name?}` | `PlaylistRead` |
| `DELETE /playlists/{id}` | | 204 |
| `POST /playlists/{id}/items` | `PlaylistItemCreate {recording_id? , track_id?, episode_track_id?, position?}` (position: insert before; default append) | 201 `PlaylistDetail` |
| `DELETE /playlists/{id}/items` | `item_id` (repeated, at least one; duplicates fine): all removed, or none and 404 if any is not an item of the playlist | `PlaylistDetail` |
| `PUT /playlists/{id}/items/order` | `PlaylistOrderWrite {item_ids}` (a permutation of all item ids, else 422) | `PlaylistDetail` |

- `PlaylistRead`: id, timestamps, `name`, `item_count`, `length_ms` (sum of known lengths),
  and with a filter, `matching_item_ids` (the items that are the filtered thing; empty
  otherwise) so the client can remove them.
- `PlaylistDetail`: `PlaylistRead` + `items: [PlaylistItemRead]` in order.
- `PlaylistItemRead`: id, `position`, `kind` (`recording` | `episode_track`), and
  - `recording: PlayableRecordingRead | null` (with playability; for an episode track: the
    recording it is matched to, if any),
  - `release_group: ReleaseGroupRead | null` (from `track_id`) and `track_id`,
  - `episode_track: PlaylistRadioEpisodeTrackRead | null`: the `track` (`RadioEpisodeTrackRead`) plus
    its episode (id, name, broadcast_at, image url, show id and name),
  - `title`, `artist` (display strings: the recording's, else the station's text),
    `length_ms` (recording length, else the slice's length),
  - `playback: PlaybackRead | null`: what plays (the recording's playability playback; the
    episode track's slice), null when it does not play.

Mutations of items return the whole detail, so the client replaces its state in one go.
Every write bumps the playlist's `updated_at`. 404 for an unknown playlist / item, 422 for a
body naming nothing, both things, an unknown recording / track / episode track, a track of another
recording, or an episode track without a slice (no time range: it could never play; an item
whose episode track loses its slice later stays).

## macOS app

- `AppSection.playlists` (toolbar picker "Library | Radio | Playlists", ⌘3). A
  `PlaylistBrowser` per window (playlists, selected playlist, its detail), its location in
  `WindowLocation` like the other two views.
- Two columns on a new `ColumnSpec.playlists`: left the playlists (name, count; "New
  Playlist" button in the header, rename inline / via context menu, Delete), right the items
  (number, title, artist, album or "show — episode", length; play state icon). Drag to
  reorder (`onMove`), Delete key / context menu "Remove from Playlist", double-click / Return
  plays from that item with the rest of the playlist queued. No detail panels in this view.
- Adding:
  - Context menu "Add to Playlist ▸" (playlists by name, Divider, "New Playlist…") on the
    tracks column and the radio tracklist (entries with a slice only).
  - A **Playlists** section in the track detail panel, after Tags: the playlists that hold
    the recording as chips (click: show the playlist; × removes it from there) and an
    "Add to Playlist" menu button.
- Playing: library items via the existing `TrackRow` → `PlayItem` path; radio items as an
  excerpt `PlayItem` (span = the slice, kind `.excerpt(episodeID:)`), so only that segment
  plays and the queue advances at its end.
- Identifiers: `toolbar.section` gains the third segment; areas `playlists`
  (`.column`, `.new`, `.row.<id>`, `.rename`), `playlistItems` (`.column`, `.row.<item>`),
  `detail.track.playlists` (`.playlist.<id>`, `.remove`, `.add`).
