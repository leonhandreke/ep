"""Radio shows, episodes and their tracklists (imported from NTS and Mixcloud,
``ep.importers.nts``, ``ep.importers.mixcloud``; shared: ``ep.importers.radio_episodes``).

Episodes list their tracklist (their episode tracks) with the station's text, the time
range of each track within the episode, the recording it was matched to (if any), whether
the library has that recording other than from radio, and how to play the track and the
whole episode.

Endpoints: shows (``GET /radio/shows``, ``/radio/shows/{id}``, ``.../episodes``), episodes
(``GET /radio/episodes/{id}``: tracklist with raw text, range, estimate flag, recording,
``in_library``/``library_playback``, the slice's and the episode's ``playback``, and
``duration_ms`` of the file, the scrubber's scale; the last entry may be open-ended),
``PATCH`` and ``DELETE`` on shows and episodes, tracklist entries written by hand
(``ep.radio_entries``): ``POST /radio/episodes/{id}/tracks`` (text, range, position, and
what it is: a library recording, a MusicBrainz recording MBID with or without a release
MBID, or only MusicBrainz artist MBIDs; resolved already, never searched),
``PATCH /radio/episode-tracks/{id}`` (text, position, re-point to a recording, by MBID or
``null``, change the range; the slice follows; the previous recording is deleted if it
was radio-only and no entry plays it any more) and ``DELETE
/radio/episode-tracks/{id}`` (the later entries move up); imports of the episode again
keep entries added by hand,
``GET /recordings/{id}/radio-appearances`` and ``/artists/{id}/radio-appearances``.
Entries have ``state`` (``in_library``, ``excerpt_only``, ``not_matched``); appearances
have ``playback``; ``GET /entity-details`` of a release group lists the radio entries
that played its tracks.

``DELETE`` of an episode removes its tracklist, slices, file source and link sources, and
the recordings (and then uncredited artists) only it knew; the audio file only with
``delete_audio=true``: a ``managed`` regular file in the managed repository whose real
path (symlinks resolved) is inside it. The rule for
recordings radio created (``ep.radio.delete_unused_recordings``): a radio-only recording
lives as long as a tracklist entry points at it; a recording in no tracklist is never
hidden.
"""

import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from pydantic import MISSING
from sqlalchemy.orm import joinedload, selectinload
from sqlmodel import Session, col, func, select

from ep import covers
from ep.api.deps import (
    PAGED,
    MusicBrainzDep,
    PageDep,
    SessionDep,
    SettingsDep,
    found_or_404,
    get_or_404,
    get_or_422,
)
from ep.api.errors import BAD_GATEWAY, CONFLICT, NOT_FOUND, unprocessable
from ep.api.reads.orders import episode_order
from ep.api.reads.playback import playback_read
from ep.api.reads.radio import EpisodeTrackPlaybacks
from ep.api.schemas import (
    RadioEpisodeDetail,
    RadioEpisodeRead,
    RadioEpisodeTrackCreate,
    RadioEpisodeTrackRead,
    RadioEpisodeTrackUpdate,
    RadioEpisodeUpdate,
    RadioShowDetail,
    RadioShowRead,
    RadioShowUpdate,
)
from ep.match_review import AcceptConflict, Accepted, NotOnMusicBrainz, match_by_mbid
from ep.metadata.musicbrainz import MusicBrainz, MusicBrainzError
from ep.models import (
    ArtistCredit,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    rel,
)
from ep.radio import RangeError, change_episode_track, delete_episode, delete_show
from ep.radio_entries import (
    MusicBrainzCreditPart,
    add_entry,
    change_text,
    delete_entry,
    match_artists,
    match_recording,
    move_entry,
)
from ep.settings import Settings

router = APIRouter(prefix="/radio", tags=["radio"])


def _remove_files(files: Sequence[Path]) -> None:
    for path in files:
        path.unlink(missing_ok=True)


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
    files = delete_show(session, show, settings, delete_audio)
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
    files = delete_episode(session, episode, settings, delete_audio)
    session.commit()
    _remove_files(files)


def _match(
    session: Session,
    musicbrainz: MusicBrainz,
    track: RadioEpisodeTrack,
    body: RadioEpisodeTrackCreate | RadioEpisodeTrackUpdate,
) -> Accepted | None:
    """Match the entry as the body says (``ep.radio_entries``); unprocessable,
    conflicting and MusicBrainz errors as HTTP errors (the caller rolls back)."""
    try:
        if body.recording_mbid is not MISSING and body.recording_mbid is not None:
            release = body.release_mbid if body.release_mbid is not MISSING else None
            return match_by_mbid(session, musicbrainz, track, body.recording_mbid, release)
        if body.artist_mbids is not MISSING and body.artist_mbids is not None:
            parts = [
                MusicBrainzCreditPart(part.mbid, part.credited_name, part.join_phrase)
                for part in body.artist_mbids
            ]
            match_artists(session, musicbrainz, track, parts)
        elif body.recording_id is not MISSING:
            if body.recording_id is not None:
                get_or_422(session, Recording, body.recording_id, ("recording_id",))
            match_recording(session, track, body.recording_id)
    except NotOnMusicBrainz as e:
        raise unprocessable((e.field,), str(e), e.value) from None
    except AcceptConflict as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e
    except MusicBrainzError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    return None


def _write(
    session: Session,
    musicbrainz: MusicBrainz,
    settings: Settings,
    change: Callable[[], tuple[RadioEpisodeTrack, Accepted | None]],
) -> RadioEpisodeTrackRead:
    """Run ``change`` and commit (everything rolled back on an error), add the cover of
    an album it added, and read the entry."""
    try:
        track, accepted = change()
        track_id = track.id
    except RangeError as e:
        session.rollback()
        raise unprocessable((e.field,), str(e), e.value, e.type) from None
    except Exception:
        session.rollback()
        raise
    session.commit()
    if accepted is not None and accepted.release_group is not None:
        assert accepted.release is not None
        if accepted.release_group.cover_uri is None:
            covers.add_release_front_cover(
                accepted.release_group, accepted.release, musicbrainz, settings
            )
            session.commit()
    track = session.get_one(RadioEpisodeTrack, track_id)
    session.refresh(track)
    return EpisodeTrackPlaybacks.load(session, [track], None).track(track)


@router.post(
    "/episodes/{id}/tracks",
    status_code=status.HTTP_201_CREATED,
    responses=NOT_FOUND | CONFLICT | BAD_GATEWAY,
)
def create_radio_episode_track(
    id: uuid.UUID,
    body: RadioEpisodeTrackCreate,
    session: SessionDep,
    musicbrainz: MusicBrainzDep,
    settings: SettingsDep,
) -> RadioEpisodeTrackRead:
    """Add a tracklist entry by hand (see ``RadioEpisodeTrackCreate`` and
    ``ep.radio_entries``): at ``position`` (the later ones move down) or last, with a
    slice of the episode file from ``start_ms`` (422 outside the file, or without a
    file), matched to what the body names (MusicBrainz MBIDs are only fetched, never
    searched: 422 if MusicBrainz does not know one or the recording is not on the
    release, 409 if the release conflicts with the library, 502 if MusicBrainz cannot
    be asked; nothing is created then). Imports of the episode again keep it."""
    episode = get_or_404(session, RadioEpisode, id)

    def change() -> tuple[RadioEpisodeTrack, Accepted | None]:
        track = add_entry(
            session,
            episode,
            body.artist_text,
            body.title_text,
            body.position,
            body.start_ms,
            body.end_ms,
            body.offset_is_estimate,
        )
        return track, _match(session, musicbrainz, track, body)

    return _write(session, musicbrainz, settings, change)


@router.patch("/episode-tracks/{id}", responses=NOT_FOUND | CONFLICT | BAD_GATEWAY)
def update_radio_episode_track(
    id: uuid.UUID,
    body: RadioEpisodeTrackUpdate,
    session: SessionDep,
    musicbrainz: MusicBrainzDep,
    settings: SettingsDep,
) -> RadioEpisodeTrackRead:
    """Change an episode track's text, position, match and/or time range. Matching: to
    another library recording (or to none), or as in ``POST
    /radio/episodes/{id}/tracks`` by ``recording_mbid`` (and ``release_mbid``) or
    ``artist_mbids``; a match by hand makes the lookup outcome ``accepted`` (imports
    keep it and do not look it up), un-matching clears that. The track's slice follows:
    it plays the new recording, and its range is the track's. A track without a slice
    gets one when a range is given (if the episode has a file; 422 outside it). The
    previous recording is deleted if it was only known from radio and no episode track
    plays it any more. Errors as for the POST; nothing is changed then."""
    track = get_or_404(session, RadioEpisodeTrack, id)

    def change() -> tuple[RadioEpisodeTrack, Accepted | None]:
        change_text(track, body.artist_text, body.title_text)
        if body.position is not MISSING:
            move_entry(session, track, body.position)
        accepted = _match(session, musicbrainz, track, body)
        change_episode_track(
            session, track, MISSING, body.start_ms, body.end_ms, body.offset_is_estimate
        )
        return track, accepted

    return _write(session, musicbrainz, settings, change)


@router.delete("/episode-tracks/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
def delete_radio_episode_track(id: uuid.UUID, session: SessionDep) -> None:
    """Delete an episode track with its slice, and its recording if that was only known
    from radio and no episode track plays it any more (the user's notes, tags, links and
    playlists keep it); the later tracks move up. An entry of the station's tracklist
    comes back with the next import of the episode."""
    track = get_or_404(session, RadioEpisodeTrack, id)
    delete_entry(session, track)
    session.commit()
