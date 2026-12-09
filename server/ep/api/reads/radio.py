"""Radio episode tracks as responses: in an episode's tracklist and in playlists
(``EpisodeTrackPlaybacks``), the radio appearances of a recording, an artist or a
release group, and the entries of the match review queue (``match_review_reads``)."""

import uuid
from collections.abc import Iterable, Mapping, Sequence

from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import contains_eager, joinedload, selectinload
from sqlmodel import Session, col, select
from sqlmodel.sql.expression import SelectOfScalar

from ep.api.entities import RecordingAlbum, recording_albums
from ep.api.reads.orders import episode_order
from ep.api.reads.playback import playback_read
from ep.api.schemas import (
    MatchCandidateRead,
    MatchReviewEntryRead,
    RadioAppearanceRead,
    RadioEpisodeRead,
    RadioEpisodeTrackRead,
    RadioEpisodeTrackState,
    RadioShowRead,
    RecordingRead,
)
from ep.models import (
    ArtistCredit,
    ArtistCreditName,
    RadioEpisode,
    RadioEpisodeTrack,
    Recording,
    Source,
    Track,
    rel,
)
from ep.playback import Playback, Resolved, resolve_where_flagged
from ep.review_queue import in_review, open_candidates


class EpisodeTrackPlaybacks:
    """Playback for episode tracks (their slices, their recordings in the library)
    and episode files, from resolved sources (``resolve_where_flagged``) that include
    the slices and the recordings' sources, and the albums of the matched recordings
    (``recording_albums``, for their covers)."""

    def __init__(
        self, resolved: Iterable[Resolved], albums: Mapping[uuid.UUID, RecordingAlbum]
    ) -> None:
        self.albums = albums
        self.by_source: dict[uuid.UUID, Playback] = {}
        self.library: dict[uuid.UUID, Playback] = {}
        for found in resolved:
            source, playback = found.source, found.playback
            if playback is None:
                continue
            self.by_source[source.id] = playback
            if found.radio is None and source.recording_id is not None:
                self.library.setdefault(source.recording_id, playback)

    @classmethod
    def load(
        cls,
        session: Session,
        tracks: Sequence[RadioEpisodeTrack],
        episode_source: uuid.UUID | None,
    ) -> EpisodeTrackPlaybacks:
        """For these episode tracks and the episode file, resolved in one query (and
        the covers in another)."""
        where = episode_track_sources(tracks, episode_source)
        return cls(
            resolve_where_flagged(session, where) if where is not None else [],
            recording_albums(session, episode_track_recordings(tracks)),
        )

    def track(self, track: RadioEpisodeTrack) -> RadioEpisodeTrackRead:
        source = track.source
        library = self.library.get(track.recording_id) if track.recording_id else None
        album = self.albums.get(track.recording_id) if track.recording_id else None
        if library is not None:
            state = RadioEpisodeTrackState.in_library
        elif track.recording_id is not None:
            state = RadioEpisodeTrackState.excerpt_only
        else:
            state = RadioEpisodeTrackState.not_matched
        return RadioEpisodeTrackRead(
            state=state,
            id=track.id,
            created_at=track.created_at,
            updated_at=track.updated_at,
            episode_id=track.episode_id,
            position=track.position,
            artist_text=track.artist_text,
            title_text=track.title_text,
            start_ms=source.start_ms if source is not None else None,
            end_ms=source.end_ms if source is not None else None,
            offset_is_estimate=track.offset_is_estimate,
            source_id=track.source_id,
            recording=(
                RecordingRead.model_validate(track.recording)
                if track.recording is not None
                else None
            ),
            cover_url=album.cover_url if album is not None else None,
            in_library=library is not None,
            library_playback=playback_read(library),
            playback=playback_read(
                self.by_source.get(track.source_id) if track.source_id else None
            ),
            musicbrainz_lookup=track.musicbrainz_lookup,
            musicbrainz_lookup_detail=track.musicbrainz_lookup_detail,
            added_by_hand=track.added_by_hand,
        )


def episode_track_recordings(tracks: Iterable[RadioEpisodeTrack]) -> set[uuid.UUID]:
    """The recordings these episode tracks are matched to."""
    return {t.recording_id for t in tracks if t.recording_id is not None}


def episode_track_sources(
    tracks: Iterable[RadioEpisodeTrack],
    *source_ids: uuid.UUID | None,
    recording_ids: Iterable[uuid.UUID] = (),
) -> ColumnElement[bool] | None:
    """SQL: the sources ``EpisodeTrackPlaybacks`` needs for these episode tracks (their
    slices and their recordings' sources), the other sources given (e.g. episode files)
    and the sources of other recordings; None if that is nothing."""
    tracks = list(tracks)
    recordings = episode_track_recordings(tracks) | set(recording_ids)
    sources = {t.source_id for t in tracks if t.source_id is not None}
    sources |= {id for id in source_ids if id is not None}
    conditions: list[ColumnElement[bool]] = []
    if recordings:
        conditions.append(col(Source.recording_id).in_(recordings))
    if sources:
        conditions.append(col(Source.id).in_(sources))
    return or_(*conditions) if conditions else None


def _appearances(session: Session, recordings: ColumnElement[bool]) -> list[RadioAppearanceRead]:
    """Episode tracks of the recordings matching ``recordings``, newest episode
    first, each with how to play it (one query for all playbacks)."""
    tracks = (
        session.exec(
            select(RadioEpisodeTrack)
            .join(rel(RadioEpisodeTrack.episode))
            .join(rel(RadioEpisode.show))
            .join(Recording, col(RadioEpisodeTrack.recording_id) == Recording.id)
            .where(recordings)
            .order_by(*episode_order, col(RadioEpisodeTrack.position))
            .options(
                contains_eager(rel(RadioEpisodeTrack.episode)).contains_eager(
                    rel(RadioEpisode.show)
                ),
                contains_eager(rel(RadioEpisodeTrack.recording))
                .joinedload(rel(Recording.artist_credit))
                .selectinload(rel(ArtistCredit.names)),
                joinedload(rel(RadioEpisodeTrack.source)),
            )
        )
        .unique()
        .all()
    )
    playbacks = _slice_playbacks(session, tracks)
    reads = []
    for track in tracks:
        assert track.recording is not None
        source = track.source
        reads.append(
            RadioAppearanceRead(
                episode_track_id=track.id,
                position=track.position,
                start_ms=source.start_ms if source is not None else None,
                end_ms=source.end_ms if source is not None else None,
                offset_is_estimate=track.offset_is_estimate,
                recording=RecordingRead.model_validate(track.recording),
                episode=RadioEpisodeRead.model_validate(track.episode),
                show=RadioShowRead.model_validate(track.episode.show),
                playback=playback_read(playbacks.get(track.source_id) if track.source_id else None),
            )
        )
    return reads


def _slice_playbacks(
    session: Session, tracks: Sequence[RadioEpisodeTrack]
) -> dict[uuid.UUID, Playback]:
    """How to play the slices of these episode tracks, by source (one query)."""
    slice_ids = [track.source_id for track in tracks if track.source_id is not None]
    if not slice_ids:
        return {}
    return {
        found.source.id: found.playback
        for found in resolve_where_flagged(session, col(Source.id).in_(slice_ids))
        if found.playback is not None
    }


def match_review_query(
    where: ColumnElement[bool] | None = None,
) -> SelectOfScalar[RadioEpisodeTrack]:
    """The episode tracks (``RadioEpisodeTrack``) with open candidates (or those
    matching ``where``), newest episode first, in tracklist order, with what
    ``match_review_reads`` renders loaded."""
    return (
        select(RadioEpisodeTrack)
        .join(rel(RadioEpisodeTrack.episode))
        .join(rel(RadioEpisode.show))
        .where(in_review() if where is None else where)
        .order_by(*episode_order, col(RadioEpisodeTrack.position))
        .options(
            contains_eager(rel(RadioEpisodeTrack.episode)).contains_eager(rel(RadioEpisode.show)),
            joinedload(rel(RadioEpisodeTrack.recording))
            .joinedload(rel(Recording.artist_credit))
            .selectinload(rel(ArtistCredit.names)),
            joinedload(rel(RadioEpisodeTrack.source)),
            selectinload(rel(RadioEpisodeTrack.candidates)),
        )
    )


def match_review_reads(
    session: Session, tracks: Sequence[RadioEpisodeTrack]
) -> list[MatchReviewEntryRead]:
    """Episode tracks as entries of the match review queue, each with its open
    candidates and how to play it (one query for all playbacks)."""
    playbacks = _slice_playbacks(session, tracks)
    reads = []
    for track in tracks:
        source = track.source
        reads.append(
            MatchReviewEntryRead(
                episode_track_id=track.id,
                position=track.position,
                artist_text=track.artist_text,
                title_text=track.title_text,
                start_ms=source.start_ms if source is not None else None,
                end_ms=source.end_ms if source is not None else None,
                offset_is_estimate=track.offset_is_estimate,
                recording=(
                    RecordingRead.model_validate(track.recording)
                    if track.recording is not None
                    else None
                ),
                episode=RadioEpisodeRead.model_validate(track.episode),
                show=RadioShowRead.model_validate(track.episode.show),
                playback=playback_read(playbacks.get(track.source_id) if track.source_id else None),
                musicbrainz_lookup=track.musicbrainz_lookup,
                musicbrainz_lookup_detail=track.musicbrainz_lookup_detail,
                candidates=[MatchCandidateRead.model_validate(c) for c in open_candidates(track)],
            )
        )
    return reads


def recording_appearances(session: Session, id: uuid.UUID) -> list[RadioAppearanceRead]:
    return _appearances(session, col(Recording.id) == id)


def artist_appearances(session: Session, id: uuid.UUID) -> list[RadioAppearanceRead]:
    credits = select(ArtistCreditName.artist_credit_id).where(ArtistCreditName.artist_id == id)
    return _appearances(session, col(Recording.artist_credit_id).in_(credits))


def release_group_appearances(session: Session, id: uuid.UUID) -> list[RadioAppearanceRead]:
    """The radio episode tracks that played a track of the release group."""
    on_it = select(Track.recording_id).where(Track.release_group_id == id)
    return _appearances(session, col(Recording.id).in_(on_it))
