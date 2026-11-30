"""Tracks: adding a track (and its recording) to a release group.

``POST /tracks`` takes ``new_recording`` (credited like the release group unless given)
and an optional position (default: last on its disc); credits may have ``new_artist``
parts (an artist created with the credit).
"""

import uuid

from fastapi import APIRouter, status
from sqlmodel import Session, func, select

from ep.api.deps import SessionDep, SettingsDep, artist_credit_from_input, get_or_404, get_or_422
from ep.api.errors import CONFLICT, NOT_FOUND
from ep.api.reads.tracks import track_read
from ep.api.schemas import TrackCreate, TrackRead, TrackUpdate
from ep.models import Recording, ReleaseGroup, Track

router = APIRouter(prefix="/tracks", tags=["tracks"])


def next_position(session: Session, release_group_id: uuid.UUID, disc: int) -> int:
    last = session.exec(
        select(func.max(Track.position)).where(
            Track.release_group_id == release_group_id, Track.disc == disc
        )
    ).one()
    return (last or 0) + 1


@router.post("", status_code=status.HTTP_201_CREATED, responses=CONFLICT)
def create_track(body: TrackCreate, session: SessionDep, settings: SettingsDep) -> TrackRead:
    """Add a track to a release group: an existing recording, or a new one created with
    it (credited like the release group unless a credit is given). Without a
    position it goes after the last track of its disc."""
    release_group = get_or_422(session, ReleaseGroup, body.release_group_id, ("release_group_id",))
    if body.recording_id is not None:
        recording = get_or_422(session, Recording, body.recording_id, ("recording_id",))
    else:
        assert body.new_recording is not None
        new = body.new_recording
        credit = (
            artist_credit_from_input(session, new.artist_credit, ("new_recording", "artist_credit"))
            if new.artist_credit is not None
            else release_group.artist_credit
        )
        recording = Recording(title=new.title, length_ms=new.length_ms, artist_credit_id=credit.id)
        session.add(recording)
    position = body.position
    if position is None:
        position = next_position(session, release_group.id, body.disc)
    track = Track(
        release_group_id=release_group.id,
        recording_id=recording.id,
        disc=body.disc,
        position=position,
        title=body.title,
    )
    session.add(track)
    session.commit()
    return track_read(session, settings, track)


@router.get("/{id}", responses=NOT_FOUND)
def get_track(id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> TrackRead:
    return track_read(session, settings, get_or_404(session, Track, id))


@router.patch("/{id}", responses=NOT_FOUND | CONFLICT)
def update_track(
    id: uuid.UUID, body: TrackUpdate, session: SessionDep, settings: SettingsDep
) -> TrackRead:
    track = get_or_404(session, Track, id)
    data = body.model_dump()
    if "recording_id" in data:
        get_or_422(session, Recording, data["recording_id"], ("recording_id",))
    track.sqlmodel_update(data)
    session.commit()
    return track_read(session, settings, track)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
def delete_track(id: uuid.UUID, session: SessionDep) -> None:
    session.delete(get_or_404(session, Track, id))
    session.commit()
