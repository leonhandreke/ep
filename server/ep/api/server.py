"""What a client shows about the server: version, library counts, sharing.

``GET /server``: version, library counts (artists and release groups shown by default
and radio-only ones, recordings, tracks, shows, episodes). The repositories are
``GET /repositories``.
"""

from importlib.metadata import version

from fastapi import APIRouter
from sqlalchemy import ScalarSelect
from sqlalchemy import select as sa_select
from sqlmodel import col, func

from ep.api.deps import SessionDep, SettingsDep
from ep.api.schemas import LibraryCountsRead, ServerRead
from ep.models import Artist, Base, RadioEpisode, RadioShow, Recording, ReleaseGroup, Track
from ep.radio import radio_only_artist, radio_only_release_group

router = APIRouter(tags=["server"])


@router.get("/server")
def get_server(session: SessionDep, settings: SettingsDep) -> ServerRead:
    """The server's version, how much the library holds (artists shown by default and
    those known only from radio, release groups, recordings, tracks, radio shows and
    episodes; one query), and whether share links can be made (``sharing``)."""

    def count(model: type[Base]) -> ScalarSelect[int]:
        return sa_select(func.count()).select_from(model).scalar_subquery()

    radio_only = func.count(col(Artist.id)).filter(radio_only_artist(col(Artist.id)))
    radio_only_release_groups = (
        sa_select(func.count())
        .select_from(ReleaseGroup)
        .where(radio_only_release_group(col(ReleaseGroup.id)))
        .scalar_subquery()
    )
    row = (
        session.connection()
        .execute(
            sa_select(
                func.count(col(Artist.id)),
                radio_only,
                count(ReleaseGroup),
                radio_only_release_groups,
                count(Recording),
                count(Track),
                count(RadioShow),
                count(RadioEpisode),
            ).select_from(Artist)
        )
        .one()
    )
    (
        artists,
        radio_only_artists,
        release_groups,
        radio_release_groups,
        recordings,
        tracks,
        shows,
        episodes,
    ) = row

    return ServerRead(
        version=version("ep"),
        counts=LibraryCountsRead(
            artists=artists - radio_only_artists,
            radio_only_artists=radio_only_artists,
            release_groups=release_groups - radio_release_groups,
            radio_only_release_groups=radio_release_groups,
            recordings=recordings,
            tracks=tracks,
            radio_shows=shows,
            radio_episodes=episodes,
        ),
        sharing=settings.public_url is not None,
    )
