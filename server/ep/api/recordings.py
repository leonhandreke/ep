"""Recordings: detail, sources, preferred source, radio appearances and merging.

``GET /recordings/{id}/sources`` (``RecordingSourceRead``): each source's role, its
ancestors (where a file came from), the file it plays from (codec, sample rate, bit
depth, bit rate, channels, duration, size, whether it is there), the import
that added that file (``imported_by``, from ``Source.meta.import_job_id``; null for one
added by hand), the radio entry of an excerpt, whether it can be chosen (``playable``),
whether it is preferred and whether it is the one that will play (``will_play``: the
preferred source if its file is there, else the default choice). The changes made from
that list answer with the whole list, so a client needs no second request: ``PUT
/recordings/{id}/preferred-source`` ``{"source_id": ...}`` chooses (null: the default),
``POST /recordings/{id}/sources`` adds a source, ``PATCH
/recordings/{id}/sources/{source_id}`` changes one the recording plays from (also an
ancestor: a shared album or episode file). The generic ``/sources``
endpoints answer with the one source. ``SourceRead`` has typed stream facts; the
extractor leftovers (``source.meta``) are not in the API.

``POST /recordings/{id}/merge-into/{other_id}`` merges two recordings that are the same
(``ep.recordings.merge_recordings``).
"""

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import MISSING
from sqlalchemy import select as sa_select
from sqlalchemy.orm import contains_eager, joinedload
from sqlmodel import Session, col, select

from ep.api.deps import (
    SessionDep,
    SettingsDep,
    artist_credit_from_input,
    found_or_404,
    get_or_404,
    get_or_422,
)
from ep.api.entities import recording_covers
from ep.api.errors import CONFLICT, NOT_FOUND, not_found, unprocessable
from ep.api.external_ids import add_external_id_routes
from ep.api.inputs import add_source, change_source
from ep.api.reads.orders import release_group_order
from ep.api.reads.playback import playability_read
from ep.api.reads.radio import recording_appearances
from ep.api.reads.sources import source_read
from ep.api.schemas import (
    FileRead,
    PreferredSourceWrite,
    RadioAppearanceRead,
    RadioEpisodeRead,
    RadioShowRead,
    RadioSliceRead,
    RecordingCreate,
    RecordingDetail,
    RecordingRead,
    RecordingSourceCreate,
    RecordingSourceRead,
    RecordingUpdate,
    SourceImportRead,
    SourceRole,
    SourceUpdate,
)
from ep.credits import delete_artist_credit_if_unused, with_credit
from ep.external_ids import delete_external_ids
from ep.models import (
    ArtistCredit,
    EntityType,
    ImportJob,
    RadioEpisode,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
    Track,
    rel,
)
from ep.notes.store import delete_annotations
from ep.playback import (
    LINK_KINDS,
    Playback,
    Resolved,
    file_exists,
    playabilities,
    resolve_where_flagged,
    try_resolve,
)
from ep.recordings import MergeConflict, merge_recordings
from ep.settings import Settings

router = APIRouter(prefix="/recordings", tags=["recordings"])
# The radio appearances, under the radio tag and listed after the radio routes (the
# order of the OpenAPI document): included in ``ep.api`` after ``radio.router``.
radio_router = APIRouter(tags=["radio"])


@router.post("", status_code=status.HTTP_201_CREATED, responses=CONFLICT)
def create_recording(body: RecordingCreate, session: SessionDep) -> RecordingRead:
    credit = artist_credit_from_input(session, body.artist_credit)
    recording = Recording.model_validate(
        body.model_dump(exclude={"artist_credit"}), update={"artist_credit_id": credit.id}
    )
    session.add(recording)
    session.commit()
    return RecordingRead.model_validate(recording)


@router.get("/{id}", responses=NOT_FOUND)
def get_recording(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> RecordingDetail:
    """A recording with the tracks (and their release groups) it appears as.

    Tracks by release group (oldest first, as on an artist), then disc and position.
    """
    recording = (
        session.exec(
            select(Recording)
            .where(Recording.id == id)
            .outerjoin(rel(Recording.tracks))
            .outerjoin(rel(Track.release_group))
            .order_by(*release_group_order, col(Track.disc), col(Track.position))
            .options(
                with_credit(Recording.artist_credit),
                contains_eager(rel(Recording.tracks))
                .contains_eager(rel(Track.release_group))
                .joinedload(rel(ReleaseGroup.artist_credit))
                .selectinload(rel(ArtistCredit.names)),
            )
        )
        .unique()
        .one_or_none()
    )
    recording = found_or_404(recording, Recording, id)
    playability = playabilities(session, [recording], settings)[recording.id]
    return RecordingDetail.from_row(
        recording,
        playability=playability_read(playability),
        cover_url=recording_covers(session, [recording.id]).get(recording.id),
    )


@router.patch("/{id}", responses=NOT_FOUND | CONFLICT)
def update_recording(id: uuid.UUID, body: RecordingUpdate, session: SessionDep) -> RecordingRead:
    """Change a recording (its preferred source: ``PUT /recordings/{id}/preferred-source``)."""
    recording = get_or_404(session, Recording, id)
    recording.sqlmodel_update(body.model_dump(exclude={"artist_credit"}))
    if body.artist_credit is not MISSING:
        old_credit = recording.artist_credit
        recording.artist_credit = artist_credit_from_input(session, body.artist_credit)
        delete_artist_credit_if_unused(session, old_credit)
    session.commit()
    return RecordingRead.model_validate(recording)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND | CONFLICT)
def delete_recording(id: uuid.UUID, session: SessionDep) -> None:
    """Delete a recording that is not a track of any release group and has no sources."""
    recording = get_or_404(session, Recording, id)
    if recording.tracks:
        raise HTTPException(status.HTTP_409_CONFLICT, "recording is still a track")
    if session.exec(select(Source.id).where(Source.recording_id == id)).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "recording still has sources")
    credit = recording.artist_credit
    delete_external_ids(session, EntityType.recording, id)
    delete_annotations(session, EntityType.recording, id)
    session.delete(recording)
    delete_artist_credit_if_unused(session, credit)
    session.commit()


@router.post("/{id}/merge-into/{other_id}", responses=NOT_FOUND | CONFLICT)
def merge_recording(id: uuid.UUID, other_id: uuid.UUID, session: SessionDep) -> RecordingRead:
    """Merge recording ``id`` into ``other_id``, the same recording: everything that
    refers to it (radio entries, sources, tracks, playlist items, external IDs, tags, its
    note, links) moves to the other, which keeps its title and credit, and it is
    deleted (``ep.recordings``). 409 if they are the same recording or MusicBrainz
    recordings with different MBIDs. Returns the recording merged into."""
    merged = get_or_404(session, Recording, id)
    into = get_or_404(session, Recording, other_id)
    try:
        merge_recordings(session, merged, into)
    except MergeConflict as e:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e
    session.commit()
    return RecordingRead.model_validate(session.get_one(Recording, other_id))


@router.get("/{id}/sources", responses=NOT_FOUND)
def list_recording_sources(
    id: uuid.UUID, session: SessionDep, settings: SettingsDep
) -> list[RecordingSourceRead]:
    """The sources of this recording, oldest first: what each is (its own file, a range
    of a shared file, a radio excerpt, a link), where it came from (its parent sources),
    the file it plays from (and whether it is there), the radio
    episode track of an excerpt, whether it can be chosen to play, whether the user chose it and
    which one will play.

    The changes made from this list (``POST /recordings/{id}/sources``,
    ``PATCH /recordings/{id}/sources/{source_id}``,
    ``PUT /recordings/{id}/preferred-source``) answer with it."""
    return _recording_source_reads(session, get_or_404(session, Recording, id), settings)


@router.post("/{id}/sources", status_code=status.HTTP_201_CREATED, responses=NOT_FOUND | CONFLICT)
def add_recording_source(
    id: uuid.UUID, body: RecordingSourceCreate, session: SessionDep, settings: SettingsDep
) -> list[RecordingSourceRead]:
    """Add a source to this recording (as ``POST /sources``: a file, a slice, a link).
    Returns the recording's sources."""
    recording = get_or_404(session, Recording, id)
    add_source(session, body, settings, recording.id)
    session.commit()
    return _recording_source_reads(session, recording, settings)


@router.patch("/{id}/sources/{source_id}", responses=NOT_FOUND | CONFLICT)
def update_recording_source(
    id: uuid.UUID,
    source_id: uuid.UUID,
    body: SourceUpdate,
    session: SessionDep,
    settings: SettingsDep,
) -> list[RecordingSourceRead]:
    """Change a source the recording plays from, as ``PATCH /sources/{id}`` does: one of
    its sources, or a source one derives from (an album or episode file shared with
    other recordings). Returns the recording's sources."""
    recording = get_or_404(session, Recording, id)
    resolved = resolve_where_flagged(session, col(Source.recording_id) == id)
    if source_id not in {s.id for r in resolved for s in (r.source, *r.ancestors)}:
        raise not_found(f"recording {id} plays from no source {source_id}")
    change_source(session, get_or_404(session, Source, source_id), body, settings)
    session.commit()
    return _recording_source_reads(session, recording, settings)


@router.put("/{id}/preferred-source", responses=NOT_FOUND)
def set_preferred_source(
    id: uuid.UUID, body: PreferredSourceWrite, session: SessionDep, settings: SettingsDep
) -> list[RecordingSourceRead]:
    """Choose which source plays (one of the recording's ``playable`` sources), or the
    default choice (``source_id`` null): the oldest library source whose file is there,
    else the oldest radio excerpt. Returns the recording's sources."""
    recording = get_or_404(session, Recording, id)
    if body.source_id is not None:
        source = get_or_422(session, Source, body.source_id, ("source_id",))
        if source.recording_id != id or try_resolve(source) is None:
            raise unprocessable(
                ("source_id",),
                "not a playable source of this recording",
                str(body.source_id),
                "value_error",
            )
    recording.preferred_source_id = body.source_id
    session.commit()
    return _recording_source_reads(session, recording, settings)


def _recording_source_reads(
    session: Session, recording: Recording, settings: Settings
) -> list[RecordingSourceRead]:
    resolved = resolve_where_flagged(session, col(Source.recording_id) == recording.id)
    playing = playabilities(session, [recording], settings)[recording.id].playback
    episode_tracks = _episode_tracks(
        session, [r.radio.episode_track_id for r in resolved if r.radio]
    )
    job_ids = {r.source.id: _import_job_id(r) for r in resolved}
    jobs = _import_jobs(session, {id for id in job_ids.values() if id is not None}, settings)
    return [
        _recording_source_read(
            r, recording, playing, episode_tracks, jobs.get(job_ids[r.source.id]), settings
        )
        for r in resolved
    ]


def _import_job_id(resolved: Resolved) -> uuid.UUID | None:
    """The import that added the source: recorded on the file it plays from
    (``Source.meta``), else on the nearest source of its chain that has one."""
    chain = [resolved.source, *resolved.ancestors]
    if (playback := resolved.playback) is not None:
        chain.sort(key=lambda s: s.id != playback.file_source_id)  # the file first
    for source in chain:
        try:
            return uuid.UUID(source.meta["import_job_id"])
        except KeyError, TypeError, ValueError:
            continue
    return None


def _import_jobs(
    session: Session, ids: set[uuid.UUID], settings: Settings
) -> dict[uuid.UUID, SourceImportRead]:
    if not ids:
        return {}
    rows = session.connection().execute(  # not the proposal and log
        sa_select(
            col(ImportJob.id),
            col(ImportJob.created_at),
            col(ImportJob.updated_at),
            col(ImportJob.kind),
            col(ImportJob.input),
            col(ImportJob.repository),
            col(ImportJob.state),
        ).where(col(ImportJob.id).in_(ids))
    )
    return {
        id: SourceImportRead(
            id=id,
            created_at=created_at,
            updated_at=updated_at,
            kind=kind,
            input=input,
            repository=repository,
            state=state,
        )
        for id, created_at, updated_at, kind, input, repository, state in rows
    }


def _episode_tracks(
    session: Session, track_ids: list[uuid.UUID]
) -> dict[uuid.UUID, RadioEpisodeTrack]:
    if not track_ids:
        return {}
    tracks = session.exec(
        select(RadioEpisodeTrack)
        .where(col(RadioEpisodeTrack.id).in_(track_ids))
        .options(joinedload(rel(RadioEpisodeTrack.episode)).joinedload(rel(RadioEpisode.show)))
    ).all()
    return {track.id: track for track in tracks}


def _recording_source_read(
    resolved: Resolved,
    recording: Recording,
    playing: Playback | None,
    episode_tracks: dict[uuid.UUID, RadioEpisodeTrack],
    imported_by: SourceImportRead | None,
    settings: Settings,
) -> RecordingSourceRead:
    source, playback = resolved.source, resolved.playback
    file: FileRead | None = None
    if playback is not None:
        node = next(
            (s for s in (source, *resolved.ancestors) if s.id == playback.file_source_id), None
        )
        if node is not None:
            file = FileRead(
                source_id=node.id,
                uri=playback.uri,
                exists=file_exists(playback, settings),
                media_type=playback.media_type,
                codec=node.codec,
                sample_rate=node.sample_rate,
                bit_depth=node.bit_depth,
                bit_rate=node.bit_rate,
                channels=node.channels,
                duration_ms=node.duration_ms,
                size=node.size,
            )
    radio = None
    if resolved.radio is not None and (
        episode_track := episode_tracks.get(resolved.radio.episode_track_id)
    ):
        radio = RadioSliceRead(
            episode_track_id=episode_track.id,
            episode=RadioEpisodeRead.model_validate(episode_track.episode),
            show=RadioShowRead.model_validate(episode_track.episode.show),
            offset_is_estimate=episode_track.offset_is_estimate,
        )
    if source.kind in LINK_KINDS:
        role = SourceRole.link
    elif radio is not None or resolved.radio is not None:
        role = SourceRole.radio_excerpt
    elif source.kind is SourceKind.slice:
        role = SourceRole.slice
    else:
        role = SourceRole.file
    return RecordingSourceRead(
        source=source_read(source, playback, settings),
        role=role,
        ancestors=[source_read(a, try_resolve(a), settings) for a in resolved.ancestors],
        file=file,
        imported_by=imported_by,
        radio=radio,
        playable=playback is not None,
        preferred=recording.preferred_source_id == source.id,
        will_play=playing is not None and playing.source_id == source.id,
    )


add_external_id_routes(router, Recording, EntityType.recording, "")


@radio_router.get("/recordings/{id}/radio-appearances", responses=NOT_FOUND)
def list_recording_radio_appearances(
    id: uuid.UUID, session: SessionDep
) -> list[RadioAppearanceRead]:
    """The radio episodes that played this recording, newest first, with the time."""
    get_or_404(session, Recording, id)
    return recording_appearances(session, id)
