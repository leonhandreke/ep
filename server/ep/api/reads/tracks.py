"""Tracks as responses (``TrackRead``: the track, its recording and how it plays)."""

from collections.abc import Sequence

from sqlmodel import Session

from ep.api.reads.playback import playability_read
from ep.api.schemas import RecordingRead, TrackRead
from ep.credits import with_credit
from ep.models import Recording, Track
from ep.playback import Playability, playabilities
from ep.settings import Settings

# Load option for track lists: what ``TrackRead`` shows of each track's recording.
with_recording = with_credit(Track.recording, Recording.artist_credit)


def track_reads(session: Session, settings: Settings, tracks: Sequence[Track]) -> list[TrackRead]:
    """Tracks with how each plays (one query for all; load the tracks ``with_recording``)."""
    found = playabilities(
        session, {track.recording.id: track.recording for track in tracks}.values(), settings
    )
    return [_track_read(track, found[track.recording_id]) for track in tracks]


def _track_read(track: Track, playability: Playability) -> TrackRead:
    return TrackRead(
        id=track.id,
        created_at=track.created_at,
        updated_at=track.updated_at,
        release_group_id=track.release_group_id,
        disc=track.disc,
        position=track.position,
        title=track.title,
        recording=RecordingRead.model_validate(track.recording),
        playability=playability_read(playability),
    )


def track_read(session: Session, settings: Settings, track: Track) -> TrackRead:
    return track_reads(session, settings, [track])[0]
