"""Artists: lists, details with counts, appearances and radio.

``GET /artists/{id}`` has counts (release groups, loose recordings, release groups they
appear on, radio episodes, radio-only). ``GET /artists/{id}/appearances``: release groups
not credited to the artist with a track whose recording is ("Bonobo feat. Rhye" on
Bonobo's album lists it for Rhye). ``GET /artists?q=`` filters by name (index-backed
``LIKE`` on the normalised columns, in sort order; ``/search`` ranks). ``GET
/artists/position`` (same ``include_radio_only`` and ``q``) gives the offset of a row in
that list, for loading the page that has it: of an artist (``id``; navigate-to) or of the
first artist sorting at or after a text (``sort_name``; type-to-select, in the database
collation's order, the list's own).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy import ColumnElement, ScalarSelect, Select, and_, exists, literal, tuple_
from sqlalchemy import select as sa_select
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, func, select

from ep.api.deps import (
    PAGED,
    MusicBrainzDep,
    PageDep,
    SessionDep,
    SettingsDep,
    WikidataDep,
    get_or_404,
)
from ep.api.entities import recording_covers
from ep.api.errors import BAD_GATEWAY, CONFLICT, NOT_FOUND, not_found
from ep.api.external_ids import add_external_id_routes
from ep.api.reads.orders import release_group_order
from ep.api.reads.playback import playability_read
from ep.api.reads.radio import artist_appearances
from ep.api.schemas import (
    ArtistCountsRead,
    ArtistCreate,
    ArtistDetail,
    ArtistPositionRead,
    ArtistRead,
    ArtistReleaseGroupRead,
    ArtistUpdate,
    PlayableRecordingRead,
    RadioAppearanceRead,
    ServiceLinkRead,
)
from ep.credits import with_credit
from ep.external_ids import delete_external_ids
from ep.metadata.musicbrainz import MusicBrainzError
from ep.models import (
    Artist,
    ArtistCreditName,
    EntityType,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Track,
)
from ep.notes.store import delete_annotations
from ep.playback import playabilities
from ep.radio import (
    radio_only_artist,
    radio_only_recording,
    radio_only_release_group,
    visible_artists,
    visible_recordings,
    visible_release_groups,
)
from ep.service_links import artist_links

router = APIRouter(prefix="/artists", tags=["artists"])
# The radio appearances, under the radio tag and listed after the radio routes (the
# order of the OpenAPI document): included in ``ep.api`` after ``radio.router``.
radio_router = APIRouter(tags=["radio"])


def _credit_ids(artist_id: uuid.UUID):
    """Subquery: the artist credits that include this artist."""
    return select(ArtistCreditName.artist_credit_id).where(ArtistCreditName.artist_id == artist_id)


def _appearances(artist_id: uuid.UUID) -> list[ColumnElement[bool]]:
    """Conditions on ``ReleaseGroup``: not credited to this artist, but with a track
    whose recording is (a featured appearance)."""
    credits = _credit_ids(artist_id)
    credited_track = (
        select(Track.id)
        .join(Recording, col(Track.recording_id) == col(Recording.id))
        .where(
            col(Track.release_group_id) == col(ReleaseGroup.id),
            col(Recording.artist_credit_id).in_(credits),
        )
        .exists()
    )
    return [~col(ReleaseGroup.artist_credit_id).in_(credits), credited_track]


def _appearances_only() -> ColumnElement[bool]:
    """Condition on ``Artist``: credited on no release group, and all of its (at least
    one) recordings are tracks of release groups: it only appears on others' albums."""
    credits = (
        select(ArtistCreditName.artist_credit_id)
        .where(col(ArtistCreditName.artist_id) == col(Artist.id))
        .correlate_except(ArtistCreditName)  # nested in EXISTS: correlate to the artist
    )
    recording = aliased(Recording)
    is_track = exists().where(col(Track.recording_id) == col(recording.id))
    has_release_group = exists().where(col(ReleaseGroup.artist_credit_id).in_(credits))
    on_album = exists().where(col(recording.artist_credit_id).in_(credits), is_track)
    off_album = exists().where(col(recording.artist_credit_id).in_(credits), ~is_track)
    return and_(~has_release_group, on_album, ~off_album)


# The order of ``GET /artists``.
_ARTIST_ORDER = (col(Artist.sort_name), col(Artist.name), col(Artist.id))

ArtistFilter = Annotated[str | None, Query(min_length=1)]


def _listed_artists(include_radio_only: bool, q: str | None) -> list[ColumnElement[bool]]:
    """The conditions of ``GET /artists`` with these parameters."""
    where = [~_appearances_only()]
    if (visible := visible_artists(include_radio_only)) is not None:
        where.append(visible)
    if q is not None:
        needle = func.ep_normalize(q)
        where.append(
            col(Artist.name_normalized).contains(needle)
            | col(Artist.sort_name_normalized).contains(needle)
            | col(Artist.original_name_normalized).contains(needle)
        )
    return where


@router.get("", responses=PAGED)
def list_artists(
    session: SessionDep,
    page: PageDep,
    include_radio_only: bool = False,
    q: ArtistFilter = None,
) -> list[ArtistRead]:
    """Artists by sort name. Artists that only appear on others' albums (credited on no
    release group, all their recordings tracks of release groups: the featured artist of
    "Bonobo feat. Rhye") are left out; their page lists the albums under
    ``/artists/{id}/appearances``. Artists only known from radio tracklists (no release
    group, only radio-only recordings, see ``ep.radio``) are left out unless
    ``include_radio_only``. ``q`` filters (still by sort name): artists whose name, sort
    name or original name contains it, ignoring case, accents and punctuation
    (index-backed; for ranked fuzzy matching use ``/search``). Where an artist or a typed
    name is in this list: ``GET /artists/position``."""
    query = select(Artist).where(*_listed_artists(include_radio_only, q))
    artists = session.exec(page.apply(session, query).order_by(*_ARTIST_ORDER))
    return [ArtistRead.model_validate(artist) for artist in artists]


@router.get("/position", responses=NOT_FOUND)
def get_artist_position(
    session: SessionDep,
    include_radio_only: bool = False,
    q: ArtistFilter = None,
    id: uuid.UUID | None = None,
    sort_name: Annotated[str | None, Query(min_length=1)] = None,
) -> ArtistPositionRead:
    """Where an artist is in ``GET /artists`` with the same ``include_radio_only`` and
    ``q``, as the ``offset`` of its row (to load the page that has it). Give exactly one
    of ``id`` (that artist; 404 if the list leaves it out) or ``sort_name`` (the first
    artist that sorts at or after it, as type-to-select does: "bjo" finds "Björk";
    past the end of the list: ``offset`` is the number of artists and ``id`` null)."""
    if (id is None) == (sort_name is None):
        error = {"type": "value_error", "loc": ("query", "id"), "input": None}
        raise RequestValidationError([{**error, "msg": "give exactly one of id and sort_name"}])
    where = _listed_artists(include_radio_only, q)
    if id is not None:
        found = session.exec(
            select(Artist.sort_name, Artist.name).where(Artist.id == id, *where)
        ).first()
        if found is None:
            raise not_found(f"artist {id} is not in this list")
        before = tuple_(*_ARTIST_ORDER) < tuple_(literal(found[0]), literal(found[1]), literal(id))
        offset = session.exec(select(func.count()).where(before, *where)).one()
        return ArtistPositionRead(offset=offset, id=id)
    before = col(Artist.sort_name) < sort_name
    offset, first = session.exec(
        select(
            select(func.count()).where(before, *where).scalar_subquery(),
            select(Artist.id)
            .where(~before, *where)
            .order_by(*_ARTIST_ORDER)
            .limit(1)
            .scalar_subquery(),
        )
    ).one()
    return ArtistPositionRead(offset=offset, id=first)


@router.post("", status_code=status.HTTP_201_CREATED, responses=CONFLICT)
def create_artist(body: ArtistCreate, session: SessionDep) -> ArtistRead:
    artist = Artist.model_validate(body, update={"sort_name": body.sort_name or body.name})
    session.add(artist)
    session.commit()
    return ArtistRead.model_validate(artist)


@router.get("/{id}", responses=NOT_FOUND)
def get_artist(id: uuid.UUID, session: SessionDep) -> ArtistDetail:
    """An artist with counts: release groups, loose recordings and release groups they
    appear on (``/appearances``), each without and with only the radio-only ones
    (``ep.radio``); radio episodes that played them; and whether the artist is known
    only from radio."""
    credits = _credit_ids(id)

    def split(query: Select, radio_only: ColumnElement[bool]) -> tuple[ScalarSelect, ...]:
        """(rows that are not radio-only, rows that are) of a count query."""
        return (
            query.where(~radio_only).scalar_subquery(),
            query.where(radio_only).scalar_subquery(),
        )

    loose = select(func.count(col(Recording.id))).where(
        col(Recording.artist_credit_id).in_(credits),
        ~exists().where(col(Track.recording_id) == col(Recording.id)),
    )
    episodes = (
        select(func.count(func.distinct(col(RadioEpisodeTrack.episode_id))))
        .join(Recording, col(RadioEpisodeTrack.recording_id) == col(Recording.id))
        .where(col(Recording.artist_credit_id).in_(credits))
    )
    release_groups = select(func.count(col(ReleaseGroup.id))).where(
        col(ReleaseGroup.artist_credit_id).in_(credits)
    )
    appearances = select(func.count(col(ReleaseGroup.id))).where(*_appearances(id))
    radio_only_rg = radio_only_release_group(col(ReleaseGroup.id))
    artist = get_or_404(session, Artist, id)
    # sqlmodel's ``select`` (and ``session.exec``) are typed for at most four columns.
    row = (
        session.connection()
        .execute(
            sa_select(
                *split(release_groups, radio_only_rg),
                *split(loose, radio_only_recording(col(Recording.id))),
                *split(appearances, radio_only_rg),
                episodes.scalar_subquery(),
                radio_only_artist(literal(id)),
            )
        )
        .one()
    )
    (
        n_release_groups,
        n_radio_release_groups,
        n_loose,
        n_radio_loose,
        n_appearances,
        n_radio_appearances,
        n_episodes,
        radio_only,
    ) = row
    return ArtistDetail.from_row(
        artist,
        counts=ArtistCountsRead(
            release_groups=n_release_groups,
            radio_only_release_groups=n_radio_release_groups,
            loose_recordings=n_loose,
            radio_only_loose_recordings=n_radio_loose,
            appearances=n_appearances,
            radio_only_appearances=n_radio_appearances,
            radio_episodes=n_episodes,
        ),
        radio_only=radio_only,
    )


@router.patch("/{id}", responses=NOT_FOUND | CONFLICT)
def update_artist(id: uuid.UUID, body: ArtistUpdate, session: SessionDep) -> ArtistRead:
    artist = get_or_404(session, Artist, id)
    artist.sqlmodel_update(body.model_dump())
    session.commit()
    return ArtistRead.model_validate(artist)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND | CONFLICT)
def delete_artist(id: uuid.UUID, session: SessionDep) -> None:
    """Delete an artist that is not credited on anything."""
    artist = get_or_404(session, Artist, id)
    if session.exec(select(ArtistCreditName.id).where(ArtistCreditName.artist_id == id)).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "artist is still credited")
    delete_external_ids(session, EntityType.artist, id)
    delete_annotations(session, EntityType.artist, id)
    session.delete(artist)
    session.commit()


@router.get("/{id}/release-groups", responses=NOT_FOUND | PAGED)
def list_artist_release_groups(
    id: uuid.UUID, session: SessionDep, page: PageDep, include_radio_only: bool = False
) -> list[ArtistReleaseGroupRead]:
    """Release groups whose artist credit includes this artist, oldest first. Radio-only
    ones (``ep.radio``) are left out unless ``include_radio_only``."""
    get_or_404(session, Artist, id)
    where = col(ReleaseGroup.artist_credit_id).in_(_credit_ids(id))
    return _release_group_list(session, page, [where], include_radio_only)


@router.get("/{id}/appearances", responses=NOT_FOUND | PAGED)
def list_artist_appearances(
    id: uuid.UUID, session: SessionDep, page: PageDep, include_radio_only: bool = False
) -> list[ArtistReleaseGroupRead]:
    """Release groups the artist appears on without being credited on them: a track's
    recording credits the artist ("Bonobo feat. Rhye" on Bonobo's album), oldest first.
    Radio-only ones (``ep.radio``) are left out unless ``include_radio_only``."""
    get_or_404(session, Artist, id)
    return _release_group_list(session, page, _appearances(id), include_radio_only)


def _release_group_list(
    session: Session,
    page: PageDep,
    where: list[ColumnElement[bool]],
    include_radio_only: bool,
) -> list[ArtistReleaseGroupRead]:
    """A page of the release groups with these conditions, oldest first, each with
    whether it is radio-only."""
    if (visible := visible_release_groups(include_radio_only)) is not None:
        where = [*where, visible]
    radio_only = radio_only_release_group(col(ReleaseGroup.id)).label("radio_only")
    query = select(ReleaseGroup, radio_only).where(*where)
    rows = session.exec(
        page.apply(session, query)
        .order_by(*release_group_order)
        .options(with_credit(ReleaseGroup.artist_credit))
    ).all()
    return [
        ArtistReleaseGroupRead.from_row(release_group, radio_only=is_radio_only)
        for release_group, is_radio_only in rows
    ]


@router.get("/{id}/recordings", responses=NOT_FOUND | PAGED)
def list_artist_recordings(
    id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    page: PageDep,
    standalone: bool | None = None,
    include_radio_only: bool = False,
) -> list[PlayableRecordingRead]:
    """Recordings whose artist credit includes this artist, by title.

    ``standalone=true``: only recordings that are not a track of any release group
    (loose tracks); ``false``: only those that are; omitted: all. Recordings only known
    from radio tracklists (``ep.radio``) are left out unless ``include_radio_only``.
    Each with how it plays.
    """
    get_or_404(session, Artist, id)
    query = select(Recording).where(col(Recording.artist_credit_id).in_(_credit_ids(id)))
    if (visible := visible_recordings(include_radio_only)) is not None:
        query = query.where(visible)
    if standalone is not None:
        has_track = select(Track.id).where(Track.recording_id == Recording.id).exists()
        query = query.where(~has_track if standalone else has_track)
    recordings = session.exec(
        page.apply(session, query)
        .order_by(col(Recording.title), col(Recording.id))
        .options(with_credit(Recording.artist_credit))
    ).all()
    found = playabilities(session, recordings, settings)
    cover_urls = recording_covers(session, (recording.id for recording in recordings))
    return [
        PlayableRecordingRead.from_row(
            recording,
            playability=playability_read(found[recording.id]),
            cover_url=cover_urls.get(recording.id),
        )
        for recording in recordings
    ]


add_external_id_routes(router, Artist, EntityType.artist, "")


@router.get("/{id}/links", responses=NOT_FOUND | BAD_GATEWAY)
def list_artist_links(
    id: uuid.UUID, session: SessionDep, musicbrainz: MusicBrainzDep, wikidata: WikidataDep
) -> list[ServiceLinkRead]:
    """The artist's links to other services, asked from MusicBrainz (cached for a day):
    Wikipedia (through Wikidata), Bandcamp, Spotify and MusicBrainz itself, in that
    order, at most one of each. Empty for an artist without MBID. 502 if MusicBrainz
    cannot be asked; without Wikipedia if only Wikidata cannot."""
    artist = get_or_404(session, Artist, id)
    if artist.mbid is None:
        return []
    try:
        links = artist_links(musicbrainz, wikidata, artist.mbid)
    except MusicBrainzError as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    return [ServiceLinkRead.model_validate(link, from_attributes=True) for link in links]


@radio_router.get("/artists/{id}/radio-appearances", responses=NOT_FOUND)
def list_artist_radio_appearances(id: uuid.UUID, session: SessionDep) -> list[RadioAppearanceRead]:
    """The radio episodes that played recordings credited to this artist, newest first."""
    get_or_404(session, Artist, id)
    return artist_appearances(session, id)
