"""MusicBrainz search, and adding artists, releases and recordings from it (metadata,
and a release's Cover Art Archive cover): entities created by hand while writing a note,
imports tried by hand, and tracks added to a playlist from MusicBrainz
(``POST /playlists/{id}/items/musicbrainz``; both add a release with
``ep.importers.musicbrainz.add_release``).

``GET /musicbrainz/search`` finds artists, releases or recordings by their name (the
text as plain words); ``GET /musicbrainz/tracks`` finds recordings by free text, every
word in the title, the artist or a release's title ("phil collins air tonight"), each
with the release to add it from (``ep.importers.mb_releases.pick_release``: of its
release group the most listened to) and its cover. Releases and recordings come most
listened to first (ListenBrainz, ``ep.metadata.popularity``) of MusicBrainz's
``CANDIDATES`` best matches. Covers are the Cover Art Archive's URLs of the release
group's front cover, for the client to load from there (a 404 for a release group
without one). Both say what the library has already (``library_id``,
``library_recording_id``, ``library_release_group_id``).

MusicBrainz's transient failures (busy or rate limited, a timeout, a dropped
connection) are retried by the client (``ep.metadata.musicbrainz.INTERACTIVE``: up to
six retries within about ten seconds of waiting); still failing, an endpoint answers
502.
"""

import uuid
from collections.abc import Collection
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import Session, col, select

from ep.api.deps import MusicBrainzDep, PopularityDep, SessionDep, SettingsDep
from ep.api.entities import entity_reads
from ep.api.errors import BAD_GATEWAY, CONFLICT, NOT_FOUND, not_found
from ep.api.schemas import (
    EntityRead,
    MusicBrainzHitRead,
    MusicBrainzImport,
    MusicBrainzSearchType,
    MusicBrainzTrackHitRead,
    MusicBrainzTrackReleaseRead,
)
from ep.importers.mb_releases import (
    artist_ids,
    group_type,
    library_releases,
    pick_release,
    telling_release,
)
from ep.importers.musicbrainz import (
    ReleaseConflict,
    add_release,
    import_artist,
    import_recording,
)
from ep.metadata.musicbrainz import (
    MBRecording,
    MBRelease,
    MusicBrainzError,
    MusicBrainzNotFound,
    cover_art_url,
    escape_lucene,
    render_artist_credit,
    words_query,
)
from ep.metadata.popularity import Popularity, by_listeners
from ep.models import Artist, Recording, ReleaseGroup

router = APIRouter(prefix="/musicbrainz", tags=["musicbrainz"])

# The fields every word of a track search is looked for in.
TRACK_FIELDS = ("recording", "artist", "release")
# How many releases or recordings a search ranks by popularity (one MusicBrainz search).
CANDIDATES = 100
# The width of the covers search hits link to.
HIT_COVER_SIZE = 250


def _cover_url(release: MBRelease) -> str | None:
    if release.release_group is None:
        return None
    return cover_art_url("release-group", release.release_group.id, HIT_COVER_SIZE)


def _by_mbid(
    session: Session,
    model: type[Artist] | type[Recording] | type[ReleaseGroup],
    mbids: Collection[uuid.UUID],
    release: bool = False,
) -> dict[uuid.UUID, uuid.UUID]:
    """MBID -> the library row's ID; for release groups by ``release_mbid`` (``release``)."""
    if not mbids:
        return {}
    column = col(ReleaseGroup.release_mbid) if release else col(model.mbid)
    rows = session.exec(select(column, model.id).where(column.in_(mbids))).all()
    return {mbid: id for mbid, id in rows if mbid is not None}


@router.get("/search", responses=BAD_GATEWAY)
def search_musicbrainz(
    session: SessionDep,
    musicbrainz: MusicBrainzDep,
    popularity: PopularityDep,
    type: MusicBrainzSearchType,
    q: Annotated[str, Query(min_length=1)],
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> list[MusicBrainzHitRead]:
    """Search MusicBrainz for artists, releases or recordings (``q`` is plain text).
    Releases and recordings: MusicBrainz's ``CANDIDATES`` best matches, the first
    ``limit`` of them most listened to (ListenBrainz, ``listener_count``; it not
    answering: by relevance); artists by relevance. Releases come with their release
    group's cover, type, country and track count; every hit with what the library has
    with its MBID (``library_id``)."""
    query = escape_lucene(q)
    try:
        match type:
            case MusicBrainzSearchType.artist:
                artists = musicbrainz.search_artists(query, limit)
                library = _by_mbid(session, Artist, [artist.id for artist in artists])
                return [
                    MusicBrainzHitRead(
                        type=type,
                        mbid=artist.id,
                        title=artist.name,
                        artist_credit=None,
                        disambiguation=artist.disambiguation,
                        date=None,
                        score=artist.score,
                        library_id=library.get(artist.id),
                    )
                    for artist in artists
                ]
            case MusicBrainzSearchType.release:
                found = musicbrainz.search_releases(query, CANDIDATES)
                listeners = popularity.release_listeners(release.id for release in found)
                releases = by_listeners(found, listeners)[:limit]
                library = _by_mbid(
                    session, ReleaseGroup, [release.id for release in releases], release=True
                )
                return [
                    MusicBrainzHitRead(
                        type=type,
                        mbid=release.id,
                        title=release.title,
                        artist_credit=render_artist_credit(release.artist_credit),
                        disambiguation=release.disambiguation,
                        date=release.date,
                        score=release.score,
                        cover_url=_cover_url(release),
                        release_type=(
                            group_type(release.release_group) if release.release_group else None
                        ),
                        country=release.country,
                        track_count=release.track_count,
                        listener_count=_count(listeners, release.id),
                        library_id=library.get(release.id),
                    )
                    for release in releases
                ]
            case MusicBrainzSearchType.recording:
                found = musicbrainz.search_recordings(query, CANDIDATES)
                listeners = popularity.recording_listeners(hit.id for hit in found)
                recordings = by_listeners(found, listeners)[:limit]
                library = _by_mbid(session, Recording, [recording.id for recording in recordings])
                return [
                    MusicBrainzHitRead(
                        type=type,
                        mbid=recording.id,
                        title=recording.title,
                        artist_credit=render_artist_credit(recording.artist_credit),
                        disambiguation=recording.disambiguation,
                        date=recording.first_release_date,
                        score=recording.score,
                        listener_count=_count(listeners, recording.id),
                        library_id=library.get(recording.id),
                    )
                    for recording in recordings
                ]
    except MusicBrainzError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e


def _count(listeners: dict[uuid.UUID, int] | None, mbid: uuid.UUID) -> int | None:
    return listeners.get(mbid, 0) if listeners is not None else None


def _track_release(
    recording: MBRecording,
    library: dict[uuid.UUID, uuid.UUID | None],
    popularity: Popularity,
) -> MBRelease | None:
    """The release to add the recording from: ``pick_release``, else (only on DJ mixes,
    live albums, others' compilations, ...) the oldest official one."""
    releases = [release for release in recording.releases if release.release_group is not None]
    artists = artist_ids(recording.artist_credit)
    return pick_release(releases, library, artists, popularity) or telling_release(releases)


@router.get("/tracks", responses=BAD_GATEWAY)
def search_musicbrainz_tracks(
    session: SessionDep,
    musicbrainz: MusicBrainzDep,
    popularity: PopularityDep,
    q: Annotated[str, Query(min_length=1)],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[MusicBrainzTrackHitRead]:
    """Search MusicBrainz for recordings by free text: every word of ``q`` in the
    recording's title, its artist or the title of a release it is on, in any order.

    The best ``CANDIDATES`` matches by MusicBrainz's relevance are ranked by
    popularity, and the first ``limit`` returned: by how many people listened to them
    (ListenBrainz, ``listener_count``), else (ListenBrainz not answering, logged) by
    how many releases they are on; then by relevance. A song's original is often far
    down MusicBrainz's own order, behind covers and remixes titled with the artist's
    name.

    Each hit comes with the release to add it from (a studio album first; of its
    release group the most listened to, ListenBrainz), its cover,
    and what the library has: the recording, and the release group imported from that
    release. Text without words (only punctuation) finds nothing."""
    try:
        query = words_query(q, TRACK_FIELDS)
    except ValueError:
        return []
    try:
        candidates = musicbrainz.search_recordings(query, CANDIDATES)
    except MusicBrainzError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    listeners = popularity.recording_listeners(hit.id for hit in candidates)
    # ListenBrainz not answering (logged): on most releases first.
    recordings = by_listeners(candidates, listeners, lambda hit: len(hit.releases))[:limit]
    # The releases' listeners in one request, for ``pick_release``.
    popularity.release_listeners(
        release.id for recording in recordings for release in recording.releases
    )
    groups = {
        release.release_group.id
        for recording in recordings
        for release in recording.releases
        if release.release_group is not None
    }
    library = library_releases(session, groups)
    picked = {
        recording.id: _track_release(recording, library, popularity) for recording in recordings
    }
    library_groups = _by_mbid(
        session,
        ReleaseGroup,
        [release.id for release in picked.values() if release is not None],
        release=True,
    )
    library_recordings = _by_mbid(session, Recording, [recording.id for recording in recordings])

    def release_read(release: MBRelease) -> MusicBrainzTrackReleaseRead:
        group = release.release_group
        return MusicBrainzTrackReleaseRead(
            mbid=release.id,
            title=release.title,
            artist_credit=render_artist_credit(
                release.artist_credit or (group.artist_credit if group else [])
            ),
            date=release.date,
            country=release.country,
            release_group_mbid=group.id if group else None,
            release_type=group_type(group) if group else None,
            track_count=release.track_count,
            cover_url=_cover_url(release),
            library_release_group_id=library_groups.get(release.id),
        )

    return [
        MusicBrainzTrackHitRead(
            mbid=recording.id,
            title=recording.title,
            artist_credit=render_artist_credit(recording.artist_credit),
            disambiguation=recording.disambiguation,
            length_ms=recording.length,
            score=recording.score,
            release=release_read(release) if (release := picked[recording.id]) else None,
            release_count=len(recording.releases),
            listener_count=_count(listeners, recording.id),
            library_recording_id=library_recordings.get(recording.id),
        )
        for recording in recordings
    ]


@router.post("/import", responses=NOT_FOUND | CONFLICT | BAD_GATEWAY)
def import_from_musicbrainz(
    body: MusicBrainzImport, session: SessionDep, musicbrainz: MusicBrainzDep, settings: SettingsDep
) -> EntityRead:
    """Add an artist, a release or a recording from MusicBrainz to the catalogue, as
    metadata (no files), and return it (with the link to write for it).

    An artist or recording with the MBID in the library is returned as it is. A
    release becomes a release group with its artists, recordings, tracks and ISRCs; rows
    with known MBIDs are reused, and importing the same release again adds only what is
    missing (409 if the release group was imported from a different release). A release
    group without a cover gets the release's front cover from the Cover Art Archive, or
    its release group's if the release has none (none there, or the Cover Art Archive
    not answering: no cover). A recording becomes a standalone recording (no track) with
    its artists and ISRCs.
    """
    entity: Artist | ReleaseGroup | Recording
    try:
        match body.type:
            case MusicBrainzSearchType.artist:
                entity = import_artist(session, musicbrainz.get_artist(body.mbid), musicbrainz)
                session.commit()
            case MusicBrainzSearchType.recording:
                entity = import_recording(
                    session, musicbrainz.get_recording(body.mbid), musicbrainz=musicbrainz
                )
                session.commit()
            case MusicBrainzSearchType.release:
                release = musicbrainz.get_release(body.mbid)
                try:
                    entity = add_release(session, release, musicbrainz, settings)
                except ReleaseConflict as e:
                    raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e
    except MusicBrainzNotFound as e:
        raise not_found(str(e)) from e
    except MusicBrainzError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    return entity_reads(session, [entity])[entity.id]
