"""Shared helpers for routers."""

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Query, Response, status
from sqlalchemy.sql.selectable import GenerativeSelect
from sqlmodel import Session, SQLModel, func, select

from ep.api.errors import not_found, unprocessable
from ep.api.schemas import ArtistCreditNameIn, Page
from ep.credits import CreditPart, get_or_create_artist_credit
from ep.db import get_session
from ep.metadata.discogs import Discogs
from ep.metadata.listenbrainz import ListenBrainz
from ep.metadata.musicbrainz import MusicBrainz
from ep.metadata.popularity import WORKER_CACHE, Popularity
from ep.metadata.wikidata import Wikidata
from ep.models import Artist, ArtistCredit
from ep.settings import Settings, get_settings

SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_musicbrainz() -> Iterator[MusicBrainz]:
    """FastAPI dependency: a MusicBrainz client for the request."""
    with MusicBrainz() as client:
        yield client


def get_listenbrainz() -> Iterator[ListenBrainz]:
    """FastAPI dependency: a ListenBrainz client for the request."""
    with ListenBrainz() as client:
        yield client


def get_discogs(settings: SettingsDep) -> Iterator[Discogs | None]:
    """FastAPI dependency: a Discogs client for the request (None without a token)."""
    if settings.discogs_token is None:
        yield None
        return
    with Discogs(settings.discogs_token) as client:
        yield client


def get_popularity(
    listenbrainz: Annotated[ListenBrainz | None, Depends(get_listenbrainz)],
    discogs: Annotated[Discogs | None, Depends(get_discogs)],
) -> Popularity:
    """FastAPI dependency: how popular recordings and releases are
    (``ep.metadata.popularity``; Discogs' answers shared with the worker's jobs)."""
    return Popularity(listenbrainz, discogs, WORKER_CACHE)


def get_wikidata() -> Iterator[Wikidata]:
    """FastAPI dependency: a Wikidata client for the request."""
    with Wikidata() as client:
        yield client


MusicBrainzDep = Annotated[MusicBrainz, Depends(get_musicbrainz)]
WikidataDep = Annotated[Wikidata, Depends(get_wikidata)]
PopularityDep = Annotated[Popularity, Depends(get_popularity)]

TOTAL_COUNT = "X-Total-Count"
PAGED: dict[int | str, dict[str, Any]] = {
    status.HTTP_200_OK: {
        "headers": {
            TOTAL_COUNT: {
                "description": "Number of items in the whole list (all pages).",
                "required": True,
                "schema": {"type": "integer"},
            }
        }
    }
}
"""``responses=`` of every endpoint that takes ``PageDep``."""


@dataclass
class Paging:
    """``limit``/``offset`` of a list endpoint (``Page``), which also reports the number
    of items in the whole list in the ``X-Total-Count`` header (``PAGED``)."""

    limit: int
    offset: int
    response: Response

    def apply[Q: GenerativeSelect](self, session: Session, query: Q) -> Q:
        """``query`` limited to this page; counts all its rows for the header."""
        rows = query.order_by(None).subquery()
        total = session.exec(select(func.count()).select_from(rows)).one()
        self.response.headers[TOTAL_COUNT] = str(total)
        return query.limit(self.limit).offset(self.offset)


def _paging(page: Annotated[Page, Query()], response: Response) -> Paging:
    return Paging(page.limit, page.offset, response)


PageDep = Annotated[Paging, Depends(_paging)]


def found_or_404[T](row: T | None, model: type[SQLModel], id: uuid.UUID) -> T:
    """``row``, which a query loaded as the ``model`` row ``id``; 404 if there is none."""
    if row is None:
        raise not_found(f"{model.__tablename__} {id} not found")
    return row


def get_or_404[T: SQLModel](
    session: Session, model: type[T], id: uuid.UUID, *, lock: bool = False
) -> T:
    """The ``model`` row ``id`` (``lock``: locked for this transaction); 404 if none."""
    return found_or_404(session.get(model, id, with_for_update=lock), model, id)


def get_or_422[T: SQLModel](
    session: Session, model: type[T], id: uuid.UUID, loc: Sequence[str | int]
) -> T:
    """Fetch a row referenced from the request body; 422 at ``loc`` if it does not exist."""
    if (row := session.get(model, id)) is None:
        raise unprocessable(loc, f"{model.__tablename__} {id} not found", str(id))
    return row


def artist_credit_from_input(
    session: Session,
    names: Sequence[ArtistCreditNameIn],
    loc: Sequence[str | int] = ("artist_credit",),
) -> ArtistCredit:
    """The credit for these names (shared if it exists); new artists are created."""
    parts = []
    for i, name in enumerate(names):
        if name.artist_id is not None:
            artist = get_or_422(session, Artist, name.artist_id, (*loc, i, "artist_id"))
        else:
            assert name.new_artist is not None
            new = name.new_artist
            artist = Artist(
                name=new.name,
                sort_name=new.sort_name or new.name,
                disambiguation=new.disambiguation,
                type=new.type,
            )
            session.add(artist)
        parts.append(CreditPart(artist, name.credited_name or artist.name, name.join_phrase))
    return get_or_create_artist_credit(session, parts)
