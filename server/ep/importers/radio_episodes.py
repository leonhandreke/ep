"""Radio episode imports (``ep.importers.nts``, ``ep.importers.mixcloud``): an episode, its
audio and its tracklist, written as radio rows (``ep.models.radio``). A station's
importer fetches the show and the episode, describes the episode's audio as one
download and its tracklist as ``StationEntry``s; this module does the rest:

1. each entry becomes an ``optional`` loose track: the station's artist and title, the
   ISRCs, external IDs and MusicBrainz recording MBID it gives (matched, and stored as
   external IDs), and its time range, a ``slice`` of the episode file; an entry without
   a start has no slice. ``StationEntry.min_length_ms`` is only roughly how long the
   entry played, never the recording's length;
2. the framework matches the entries (MBID, then ISRC/external ids, then fuzzy artist
   + title): confident matches are used, clear misses become new standalone recordings
   (and artists), and only the uncertain middle raises an issue. Those issues do not
   block (``optional``): the episode applies with the entry unmatched (its row and
   slice exist, without a recording), and the job stays in ``needs_review`` until the
   issue is answered; running it again with the answer adds the recording and reuses
   everything else;
3. looks up the MusicBrainz album of each entry not on a library album yet
   (``ep.importers.radio_albums``: by MBID, a fingerprint of its slice on AcoustID
   when ``EP_ACOUSTID_API_KEY`` is set, ISRC, else a confident search; quietly, never
   an issue). Fingerprints need the episode file while building: it is downloaded
   then (``ep.importers.framework.download_early``), before matching, unless it is in
   the library already (a re-import) or no entry is fingerprinted. Applying adds it
   as a release group with all its tracks, the
   entry's recording as its track, and its Cover Art Archive cover (the release
   group's if the release has none). Without files it is radio-only (``ep.radio``).
   A recording found for sure without an album to add still gives the entry's
   recording its MBID. Importing an episode again looks up the entries still without
   an album (how episodes imported before get theirs). One release per release group:
   an entry found on another pressing of an album the library or the job has becomes
   that album's track of the same song; an entry's loose recording that is a library
   recording (by the MBID found) is merged into it, unless both have files
   (``ep.recordings``; else the outcome says why);
4. ``apply`` writes the radio rows: the show and the episode (found by station + slug
   and by URL: importing an episode again updates it), and one ``radio_episode_track``
   per entry with the station's text, the recording, the slice and how its
   MusicBrainz lookup went. An entry it cannot match surely is left
   unmatched, with the outcome saying why: radio does not feed the review queue
   (``ep.match_review``, the user's decision; open candidates earlier imports stored
   are dropped). Decisions a person made on them before stay (an accepted entry is not
   looked up again, rejected recordings are not taken); an entry whose text changed
   loses them. Entries already in the library from an
   earlier import (same text) keep their recording and time range (as edited since,
   e.g. with ``PATCH /radio/episode-tracks/{id}``). Slices and radio-only recordings
   that no entry plays any more (the station corrected or removed an entry) are
   deleted (``ep.radio.delete_unused_recordings``), after the loose recordings found
   to be library recordings are merged into those (``merge_recording_id``). An
   entry's recording whose MBID MusicBrainz merged into another (``merged_mbid``), or
   whose MBID's recording does not fit the station's text where the lookup found one
   that does (``replaced_mbid``), gets the track's MBID first, unless a library
   recording has it. Entries added by hand (``added_by_hand``, ``ep.radio_entries``) are
   not the station's: they are neither matched, looked up, changed nor removed, and each
   stays after as many of the station's entries as it was after before (at most all of
   them; an episode without a tracklist keeps them as they are). The station's entries
   are found again by their place among the station's (and their text), not by their
   position.

An episode without a tracklist imports as the episode with its audio and no entries
(nothing to match or look up); the app says "No tracklist." and plays the whole episode.

The station's genres and moods (``radio.episode.genres``/``moods``) become tags of the
episode when the import creates it; importing it again leaves its tags alone
(``ep.notes.tags``).

Details: a track played twice is one recording (radio entries do not "take" library
rows from each other; new ones are shared within the job by MBID, ISRC/external ID or
normalised text). A library recording matched by text keeps its metadata, but gains the
station's recording MBID if it has none and nothing else has it (framework-wide, as
artists and release groups do; not when two tracks of the job with different MBIDs
matched it). Images go to ``_covers/radio-show/`` and ``_covers/radio-episode/`` (``GET
/covers/radio-show/{id}``, ``/covers/radio-episode/{id}``); the episode file to
``_radio/<station>/<Show>/<YYYY-MM-DD Episode>.<ext>``. The audio download has a 6 hour
timeout. Not kept on a re-import: an entry un-matched by hand (``recording_id: null``)
is matched again. Genres and moods stay in the proposal for tags.
"""

import uuid
from dataclasses import dataclass, field
from pathlib import PurePath

from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from ep import covers
from ep.importers.download import YtDlpImporter
from ep.importers.framework import (
    Applied,
    JobContext,
    download_early,
    existing,
    fetch_incoming_image,
    safe_name,
)
from ep.importers.proposal import (
    IncomingArtist,
    IncomingCreditPart,
    IncomingExternalId,
    IncomingImage,
    IncomingMedium,
    IncomingRadioEpisodeTrack,
    IncomingTrack,
    LogLevel,
    Proposal,
)
from ep.importers.radio_albums import add_albums, find_albums
from ep.match_review import clear_candidates, drop_open_candidates, rejected_mbids, reviewed
from ep.models import (
    EntityType,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    Source,
    SourceKind,
    rel,
)
from ep.notes.tags import add_imported_tags
from ep.radio import delete_unused_recordings, delete_unused_slices, radio_only_ids
from ep.recordings import has_library_source, merge_recordings

# Seconds an episode download may take (two hours of audio, ~150 MB).
EPISODE_DOWNLOAD_TIMEOUT = 6 * 3600
# MusicBrainz's names for missing text.
UNKNOWN_ARTIST = "[unknown]"
UNTITLED = "[untitled]"


@dataclass
class StationEntry:
    """A tracklist entry as the station gives it."""

    artist: str
    title: str
    # The station's id of the entry (NTS's uid), else None: the track key uses the
    # position.
    uid: str | None
    # Within the episode, in ms; no start: no slice.
    start_ms: int | None
    end_ms: int | None
    # The time range is an estimate (typed in, not detected).
    estimate: bool = False
    isrcs: list[str] = field(default_factory=list)
    external_ids: list[IncomingExternalId] = field(default_factory=list)
    # A MusicBrainz recording MBID.
    mbid: uuid.UUID | None = None
    # Roughly how long it was detected playing (``IncomingTrack.min_length_ms``).
    min_length_ms: int | None = None


def _credit(proposal: Proposal, name: str) -> list[IncomingCreditPart]:
    """One incoming artist for the artist text as given ("A, B" is not split: the
    matcher compares it with whole credits and their single artists)."""
    key = f"name:{name.casefold()}"
    if not any(artist.key == key for artist in proposal.artists):
        proposal.artists.append(IncomingArtist(key=key, name=name))
    return [IncomingCreditPart(artist_key=key, credited_name=name)]


class RadioImporter(YtDlpImporter):
    """What radio episode importers share; a station's ``build`` sets ``proposal.radio``
    (with the episode's medium), then calls ``add_tracklist`` and ``finish_build``."""

    download_timeout = EPISODE_DOWNLOAD_TIMEOUT
    # The station's folder under ``_radio`` in the managed library.
    station_name: str

    def add_tracklist(
        self, ctx: JobContext, proposal: Proposal, entries: list[StationEntry]
    ) -> None:
        """The entries as optional loose tracks and radio entries; an entry imported
        before (same text) keeps its recording, time range and decisions."""
        radio = proposal.radio
        assert radio is not None
        url = radio.episode.url
        known = self._known_entries(ctx, url)
        for position, entry in enumerate(entries, start=1):
            artist = entry.artist.strip() or UNKNOWN_ARTIST
            title = entry.title.strip() or UNTITLED
            start, end = entry.start_ms, entry.end_ms
            track = IncomingTrack(
                key=f"{url}#{entry.uid or position}",
                medium_key=radio.medium_key if start is not None else None,
                start_ms=start,
                end_ms=end,
                position=position,
                title=title,
                credit=_credit(proposal, artist),
                isrcs=list(entry.isrcs),
                external_ids=list(entry.external_ids),
                mbid=entry.mbid,
                min_length_ms=entry.min_length_ms,
                optional=True,
            )
            # The same entry as imported before: same text, at this position if it is
            # still there (the station may have added or removed entries before it).
            same = known.get((artist, title), [])
            ranked = next((r for r in same if r[0] == position), same[0] if same else None)
            row = None
            if ranked is not None:
                same.remove(ranked)
                row = ranked[1]
                # In the library from an earlier import: keep its recording and range.
                if row.recording is not None:
                    track.target = existing(row.recording)
                if row.source is not None and row.source.kind is SourceKind.slice:
                    track.start_ms, track.end_ms = row.source.start_ms, row.source.end_ms
                    start, end = track.start_ms, track.end_ms
            proposal.loose_tracks.append(track)
            incoming = IncomingRadioEpisodeTrack(
                position=position,
                track_key=track.key,
                artist_text=artist,
                title_text=title,
                start_ms=start,
                end_ms=end,
                offset_is_estimate=entry.estimate,
            )
            if row is not None:
                # A person's decisions on its candidates (``ep.match_review``) stay.
                incoming.reviewed = reviewed(row)
                incoming.rejected_mbids = rejected_mbids(row)
            radio.entries.append(incoming)
        estimated = sum(entry.estimate for entry in entries)
        untimed = sum(entry.start_ms is None for entry in entries)
        if estimated or untimed:
            ctx.log(f"{estimated} entries have estimated times, {untimed} have none (no slice)")

    def finish_build(self, ctx: JobContext, proposal: Proposal, medium: IncomingMedium) -> None:
        """The entries' MusicBrainz albums, and the show's and episode's images."""
        radio = proposal.radio
        assert radio is not None
        # The episode file, for fingerprints of the entries' slices: downloaded now if
        # it is not in the library yet (only when an entry is fingerprinted).
        find_albums(ctx, self, proposal, lambda: download_early(ctx, self, medium))
        for image in (radio.show.image, radio.episode.image):
            if image is not None:
                fetch_incoming_image(ctx, self, image)

    def _known_entries(
        self, ctx: JobContext, url: str
    ) -> dict[tuple[str, str], list[tuple[int, RadioEpisodeTrack]]]:
        """The station's tracklist of the episode as imported before (no entries added by
        hand), by artist and title text, each with its place among the station's."""
        episode = ctx.session.exec(
            select(RadioEpisode)
            .where(RadioEpisode.url == url)
            .options(
                selectinload(rel(RadioEpisode.tracks)).selectinload(rel(RadioEpisodeTrack.source)),
                selectinload(rel(RadioEpisode.tracks)).selectinload(
                    rel(RadioEpisodeTrack.recording)
                ),
                selectinload(rel(RadioEpisode.tracks)).selectinload(
                    rel(RadioEpisodeTrack.candidates)
                ),
            )
        ).first()
        known: dict[tuple[str, str], list[tuple[int, RadioEpisodeTrack]]] = {}
        station = [track for track in episode.tracks if not track.added_by_hand] if episode else []
        for rank, track in enumerate(sorted(station, key=lambda t: t.position), start=1):
            known.setdefault((track.artist_text, track.title_text), []).append((rank, track))
        return known

    def library_path(self, proposal: Proposal, medium: IncomingMedium) -> PurePath:
        assert proposal.radio is not None
        episode = proposal.radio.episode
        name = episode.name
        if episode.broadcast_at is not None:
            name = f"{episode.broadcast_at:%Y-%m-%d} {name}"
        return PurePath(
            "_radio", self.station_name, safe_name(proposal.radio.show.name), safe_name(name)
        )

    def link_page(self, ctx: JobContext, file: Source, page_url: str) -> None:
        """Link the episode file's source chain to the episode page, where the file came
        from elsewhere (NTS: its SoundCloud upload). Nothing by default: the page is the
        file's origin."""

    def apply(self, ctx: JobContext, proposal: Proposal, applied: Applied) -> None:
        radio = proposal.radio
        if radio is None:
            return
        session = ctx.session
        show = session.exec(
            select(RadioShow).where(
                RadioShow.station == radio.show.station, RadioShow.slug == radio.show.slug
            )
        ).first()
        if show is None:
            show = RadioShow(station=radio.show.station, slug=radio.show.slug, name=radio.show.name)
            session.add(show)
        show.name, show.description = radio.show.name, radio.show.description
        self._image(ctx, "radio-show", show, radio.show.image)

        incoming = radio.episode
        episode = session.exec(select(RadioEpisode).where(RadioEpisode.url == incoming.url)).first()
        if episode is None:
            episode = RadioEpisode(
                show_id=show.id, slug=incoming.slug, name=incoming.name, url=incoming.url
            )
            session.add(episode)
            # Only for an episode the import creates: re-importing keeps the user's tags.
            add_imported_tags(
                session, EntityType.radio_episode, episode.id, [*incoming.genres, *incoming.moods]
            )
        episode.show_id = show.id
        episode.slug, episode.name = incoming.slug, incoming.name
        episode.description, episode.location = incoming.description, incoming.location
        episode.broadcast_at = incoming.broadcast_at
        self._image(ctx, "radio-episode", episode, incoming.image)
        if (file := applied.files.get(radio.medium_key)) is not None:
            episode.source_id = file.id
            self.link_page(ctx, file, incoming.url)
        session.flush()

        tracks = sorted(episode.tracks, key=lambda track: track.position)
        station = [track for track in tracks if not track.added_by_hand]
        # Entries added by hand stay after as many of the station's entries as before;
        # the station's rows are reused by their place among the station's.
        places = self._places(session, tracks, len(radio.entries))
        rows = dict(enumerate(station, start=1))
        # What the rows played before: slices and radio-only recordings no entry uses
        # any more are deleted below (``ep.radio``).
        old_recordings = radio_only_ids(
            session, (row.recording_id for row in rows.values() if row.recording_id)
        )
        old_slices = {row.source_id for row in rows.values() if row.source_id is not None}
        for entry in radio.entries:
            row = rows.pop(entry.position, None)
            if row is None:
                row = RadioEpisodeTrack(
                    episode_id=episode.id,
                    position=places[entry.position],
                    artist_text=entry.artist_text,
                    title_text=entry.title_text,
                )
                session.add(row)
            row.position = places[entry.position]
            recording = applied.recordings.get(entry.track_key)
            source = applied.sources.get(entry.track_key)
            if (row.artist_text, row.title_text) != (entry.artist_text, entry.title_text):
                clear_candidates(row)  # another entry now: what was decided is not for it
            row.artist_text, row.title_text = entry.artist_text, entry.title_text
            row.recording_id = recording.id if recording is not None else None
            row.source_id = (
                source.id if source is not None and source.kind is SourceKind.slice else None
            )
            row.offset_is_estimate = entry.offset_is_estimate
            if entry.lookup is not None:
                row.musicbrainz_lookup = entry.lookup.outcome
                row.musicbrainz_lookup_detail = entry.lookup.detail
            # Radio does not feed the review queue (the user's decision): open candidates
            # an earlier import stored go.
            drop_open_candidates(row)
        for gone in rows.values():  # no longer in the station's tracklist
            session.delete(gone)
        self._follow_merged_mbids(ctx, proposal, applied)
        self._merge(ctx, radio.entries, applied)
        delete_unused_slices(session, old_slices)
        if dropped := delete_unused_recordings(session, old_recordings):
            ctx.log(f"radio: {dropped} recording(s) no tracklist entry plays any more deleted")
        session.flush()
        albums = add_albums(ctx, radio.entries, applied, radio.library_covers)
        matched = sum(applied.recordings.get(e.track_key) is not None for e in radio.entries)
        ctx.log(
            f"radio: {show.name!r} / {episode.name!r}, {len(radio.entries)} entries, "
            f"{matched} with a recording, {albums} album(s) added from MusicBrainz"
        )

    def _places(
        self, session: Session, tracks: list[RadioEpisodeTrack], entries: int
    ) -> dict[int, int]:
        """Where the station's ``entries`` go (their position by their place among the
        station's): each entry added by hand (of ``tracks``, the episode's rows in
        order) stays after as many of the station's entries as it was after (at most
        all), and gets its new position here. Every row is parked at a negative
        position first (flushed), so that the new positions never collide."""
        for parked, track in enumerate(tracks, start=1):
            track.position = -parked
        session.flush()
        after: dict[int, list[RadioEpisodeTrack]] = {}
        before = 0
        for track in tracks:
            if track.added_by_hand:
                after.setdefault(min(before, entries), []).append(track)
            else:
                before += 1
        places: dict[int, int] = {}
        position = 0
        for place in range(entries + 1):
            if place:
                position += 1
                places[place] = position
            for track in after.get(place, []):
                position += 1
                track.position = position
        return places

    def _follow_merged_mbids(self, ctx: JobContext, proposal: Proposal, applied: Applied) -> None:
        """An entry's recording, made by an earlier import, with an MBID MusicBrainz has
        merged into another (``merged_mbid``, ``ep.importers.radio_albums``), or with
        one whose recording does not fit the station's text where the lookup found
        another that does (``replaced_mbid``), gets the track's MBID, unless another
        recording has it (then ``_merge`` merges it into that one, if the lookup found
        so)."""
        assert proposal.radio is not None
        session = ctx.session
        tracks = {track.key: track for track in proposal.loose_tracks}
        for entry in proposal.radio.entries:
            recording = applied.recordings.get(entry.track_key)
            current = tracks[entry.track_key].mbid
            old = entry.merged_mbid or entry.replaced_mbid
            if old is None or recording is None or current is None or recording.mbid != old:
                continue
            taken = session.exec(select(Recording.id).where(Recording.mbid == current)).first()
            if taken is not None:
                continue
            recording.mbid = current
            session.flush()
            why = (
                f"into which {old} was merged"
                if entry.merged_mbid is not None
                else f"not {old}, which does not fit the station's text"
            )
            ctx.log(
                f"radio: recording {recording.id} ({recording.title!r}) now has MusicBrainz "
                f"{current}, {why}"
            )

    def _merge(
        self, ctx: JobContext, entries: list[IncomingRadioEpisodeTrack], applied: Applied
    ) -> None:
        """Merge the loose recordings earlier imports made of entries into the library
        recordings the lookups found they are (``merge_recording_id``,
        ``ep.importers.radio_albums``), unless that changed since building (it gained an
        MBID, both have files now)."""
        session = ctx.session
        for entry in entries:
            into = applied.recordings.get(entry.track_key)
            if entry.merge_recording_id is None or into is None:
                continue
            merged = session.get(Recording, entry.merge_recording_id)
            if merged is None or merged.id == into.id:
                continue  # merged already (another entry of it)
            if (
                merged.mbid not in (None, entry.merged_mbid, entry.replaced_mbid)
                or merged.tracks
                or (has_library_source(session, merged.id) and has_library_source(session, into.id))
            ):
                ctx.log(
                    f"{entry.position}. {entry.title_text}: recording {merged.id} not merged "
                    f"into {into.id}: it changed since the lookup",
                    LogLevel.warning,
                )
                continue
            title, merged_id = merged.title, merged.id
            if merged.mbid is not None:  # merged on MusicBrainz into ``into``'s, or not it
                merged.mbid = None
            merge_recordings(session, merged, into)
            ctx.log(
                f"radio: recording {merged_id} ({title!r}) merged into {into.id} "
                f"({into.title!r}): its slices, sources, playlist items and links follow"
            )

    def _image(
        self,
        ctx: JobContext,
        kind: str,
        row: RadioShow | RadioEpisode,
        image: IncomingImage | None,
    ) -> None:
        """Store a fetched show or episode image (replacing the previous one)."""
        if image is None or image.path is None:
            return
        try:
            data = ctx.local_path(image.path).read_bytes()
            new = row.image_uri is None
            row.image_uri = covers.replace_image(kind, row.id, data, row.image_uri, ctx.settings)
        except (OSError, ValueError) as e:
            ctx.log(f"{kind} image not used: {e}", LogLevel.warning)
            return
        written = covers.cover_file(row.image_uri, ctx.settings)
        if new and written is not None:
            ctx.rollback_actions.append(lambda: written.unlink(missing_ok=True))


__all__ = [
    "EPISODE_DOWNLOAD_TIMEOUT",
    "UNKNOWN_ARTIST",
    "UNTITLED",
    "RadioImporter",
    "StationEntry",
]
