"""Radio shows, episodes and their tracklists (imported from NTS, ``ep.importers.nts``).

Episodes list their tracklist (their episode tracks) with the station's text, the time
range of each track within the episode, the recording it was matched to (if any), whether
the library has that recording other than from radio, and how to play the track and the
whole episode.

Endpoints: shows (``GET /radio/shows``, ``/radio/shows/{id}``, ``.../episodes``), episodes
(``GET /radio/episodes/{id}``: tracklist with raw text, range, estimate flag, recording,
``in_library``/``library_playback``, the slice's and the episode's ``playback``, and
``duration_ms`` of the file, the scrubber's scale; the last entry may be open-ended),
``PATCH`` and ``DELETE`` on shows and episodes, ``PATCH /radio/episode-tracks/{id}``
(re-point to a recording or ``null``, change the range; the slice follows; the previous
recording is deleted if it was radio-only and no entry plays it any more),
``GET /recordings/{id}/radio-appearances`` and ``/artists/{id}/radio-appearances``.
Entries have ``state`` (``in_library``, ``excerpt_only``, ``not_matched``); appearances
have ``playback``; ``GET /entity-details`` of a release group lists the radio entries
that played its tracks.

``DELETE`` of an episode removes its tracklist, slices, file source and link sources, and
the recordings (and then uncredited artists) only it knew; the audio file only with
``delete_audio=true``: a ``managed`` regular file whose real path (symlinks, ``..``
resolved) is in the library and in no watched directory or other media root. The rule for
recordings radio created (``ep.radio.delete_unused_recordings``): a radio-only recording
lives as long as a tracklist entry points at it; a recording in no tracklist is never
hidden.
"""

import uuid
from collections.abc import Sequence
from pathlib import Path

from fastapi import APIRouter, status
from pydantic import MISSING
from sqlalchemy.orm import joinedload, selectinload
from sqlmodel import Session, col, func, select

from ep.api.deps import (
    PAGED,
    PageDep,
    SessionDep,
    SettingsDep,
    found_or_404,
    get_or_404,
    get_or_422,
)
from ep.api.errors import CONFLICT, NOT_FOUND, unprocessable
from ep.api.reads.orders import episode_order
from ep.api.reads.playback import playback_read
from ep.api.reads.radio import EpisodeTrackPlaybacks
from ep.api.schemas import (
    RadioEpisodeDetail,
    RadioEpisodeRead,
    RadioEpisodeTrackRead,
    RadioEpisodeTrackUpdate,
    RadioEpisodeUpdate,
    RadioShowDetail,
    RadioShowRead,
    RadioShowUpdate,
)
from ep.models import (
    ArtistCredit,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    WatchDir,
    rel,
)
from ep.radio import RangeError, change_episode_track, delete_episode, delete_show
from ep.settings import Settings

router = APIRouter(prefix="/radio", tags=["radio"])


def _remove_files(files: Sequence[Path]) -> None:
    for path in files:
        path.unlink(missing_ok=True)


def _protected(session: Session, settings: Settings) -> list[Path]:
    """Directories whose files are never deleted: the watched directories and every
    media root other than the managed library."""
    library = settings.library_dir.resolve()
    roots = [root for root in settings.media_roots if root.resolve() != library]
    return [*roots, *(Path(path) for path in session.exec(select(WatchDir.path)).all())]


# Shows


@router.get("/shows", responses=PAGED)
def list_radio_shows(session: SessionDep, page: PageDep) -> list[RadioShowRead]:
    """Radio shows, by name."""
    shows = session.exec(
        page.apply(session, select(RadioShow)).order_by(col(RadioShow.name), col(RadioShow.id))
    )
    return [RadioShowRead.model_validate(show) for show in shows]


@router.get("/shows/{id}", responses=NOT_FOUND)
def get_radio_show(id: uuid.UUID, session: SessionDep) -> RadioShowDetail:
    """A show with its number of episodes."""
    count = select(func.count(col(RadioEpisode.id))).where(RadioEpisode.show_id == id)
    row = session.exec(select(RadioShow, count.scalar_subquery()).where(RadioShow.id == id)).first()
    show, episode_count = found_or_404(row, RadioShow, id)
    return RadioShowDetail.from_row(show, episode_count=episode_count)


@router.patch("/shows/{id}", responses=NOT_FOUND | CONFLICT)
def update_radio_show(id: uuid.UUID, body: RadioShowUpdate, session: SessionDep) -> RadioShowRead:
    show = get_or_404(session, RadioShow, id)
    show.sqlmodel_update(body.model_dump())
    session.commit()
    return RadioShowRead.model_validate(show)


@router.delete("/shows/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
def delete_radio_show(
    id: uuid.UUID, session: SessionDep, settings: SettingsDep, delete_audio: bool = False
) -> None:
    """Delete a show with its episodes (see ``DELETE /radio/episodes/{id}``)."""
    show = get_or_404(session, RadioShow, id)
    files = delete_show(
        session, show, settings.library_dir, delete_audio, _protected(session, settings)
    )
    session.commit()
    _remove_files(files)


@router.get("/shows/{id}/episodes", responses=NOT_FOUND | PAGED)
def list_radio_show_episodes(
    id: uuid.UUID, session: SessionDep, page: PageDep
) -> list[RadioEpisodeRead]:
    """A show's episodes, newest first."""
    get_or_404(session, RadioShow, id)
    query = select(RadioEpisode).where(RadioEpisode.show_id == id)
    episodes = session.exec(page.apply(session, query).order_by(*episode_order))
    return [RadioEpisodeRead.model_validate(episode) for episode in episodes]


# Episodes


def _load_episode(session: Session, id: uuid.UUID) -> RadioEpisode:
    episode = (
        session.exec(
            select(RadioEpisode)
            .where(RadioEpisode.id == id)
            .options(
                joinedload(rel(RadioEpisode.show)),
                selectinload(rel(RadioEpisode.tracks))
                .joinedload(rel(RadioEpisodeTrack.recording))
                .joinedload(rel(Recording.artist_credit))
                .selectinload(rel(ArtistCredit.names)),
                selectinload(rel(RadioEpisode.tracks)).joinedload(rel(RadioEpisodeTrack.source)),
                joinedload(rel(RadioEpisode.source)),
            )
        )
        .unique()
        .one_or_none()
    )
    return found_or_404(episode, RadioEpisode, id)


@router.get("/episodes/{id}", responses=NOT_FOUND)
def get_radio_episode(id: uuid.UUID, session: SessionDep) -> RadioEpisodeDetail:
    """An episode with its show and its tracklist, in order."""
    episode = _load_episode(session, id)
    playbacks = EpisodeTrackPlaybacks.load(session, episode.tracks, episode.source_id)
    return RadioEpisodeDetail.from_row(
        episode,
        playback=playback_read(
            playbacks.by_source.get(episode.source_id) if episode.source_id else None
        ),
        duration_ms=episode.source.duration_ms if episode.source is not None else None,
        tracks=[playbacks.track(track) for track in episode.tracks],
    )


@router.patch("/episodes/{id}", responses=NOT_FOUND | CONFLICT)
def update_radio_episode(
    id: uuid.UUID, body: RadioEpisodeUpdate, session: SessionDep
) -> RadioEpisodeRead:
    episode = get_or_404(session, RadioEpisode, id)
    episode.sqlmodel_update(body.model_dump())
    session.commit()
    return RadioEpisodeRead.model_validate(episode)


@router.delete("/episodes/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
def delete_radio_episode(
    id: uuid.UUID, session: SessionDep, settings: SettingsDep, delete_audio: bool = False
) -> None:
    """Delete an episode with its tracklist, its slices and episode file source, and the
    recordings (with their artists) that only this episode knew. Recordings that are in
    the library otherwise keep everything but their slice. The audio file stays unless
    ``delete_audio`` (only a file EP downloaded into the managed library is deleted)."""
    episode = get_or_404(session, RadioEpisode, id)
    files = delete_episode(
        session, episode, settings.library_dir, delete_audio, _protected(session, settings)
    )
    session.commit()
    _remove_files(files)


@router.patch("/episode-tracks/{id}", responses=NOT_FOUND)
def update_radio_episode_track(
    id: uuid.UUID, body: RadioEpisodeTrackUpdate, session: SessionDep
) -> RadioEpisodeTrackRead:
    """Re-point an episode track to another recording (or to none) and/or adjust its
    time range within the episode. The track's slice follows: it plays the new
    recording, and its range is the track's. A track without a slice gets one when a
    range is given (if the episode has a file). The previous recording is deleted if it
    was only known from radio and no episode track plays it any more."""
    track = get_or_404(session, RadioEpisodeTrack, id)
    if body.recording_id is not MISSING and body.recording_id is not None:
        get_or_422(session, Recording, body.recording_id, ("recording_id",))
    try:
        change_episode_track(
            session, track, body.recording_id, body.start_ms, body.end_ms, body.offset_is_estimate
        )
    except RangeError as e:
        raise unprocessable((e.field,), str(e), e.value, e.type) from None
    session.commit()
    session.refresh(track)
    return EpisodeTrackPlaybacks.load(session, [track], None).track(track)
