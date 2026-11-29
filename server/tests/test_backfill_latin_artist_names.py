"""``scripts/backfill_latin_artist_names.py``: library artists imported before 8c04178
take their Latin-script name."""

import uuid

import pytest
from sqlmodel import Session

from ep.credits import CreditPart, get_or_create_artist_credit
from ep.metadata.musicbrainz import MBArtist, MusicBrainzError
from ep.models import Artist
from scripts.backfill_latin_artist_names import backfill
from tests.mock_musicbrainz import FLOATING_POINTS, SHINICHI_ATOBE, MockMusicBrainz

RENAMED = "artist '跡部進一' renamed to 'Shinichi Atobe'"


def _old_style_atobe(session: Session, **fields: str) -> Artist:
    """Shinichi Atobe as imported before artists were named by their alias."""
    values = {"name": "跡部進一", "sort_name": "Atobe, Shinichi", **fields}
    artist = Artist(mbid=uuid.UUID(SHINICHI_ATOBE), **values)
    session.add(artist)
    session.flush()
    return artist


def _alias_lookups(mb: MockMusicBrainz) -> list[str]:
    return [r.url.path for r in mb.requests if r.url.params.get("inc") == "aliases"]


def test_backfill_renames_an_artist_still_named_by_musicbrainz(session: Session) -> None:
    """The artist takes its Latin-script name, the old one becomes the original name
    (the sort name, in Latin script, stays), committed; its credit keeps its credited
    name. One aliases lookup, for him only: Latin-named artists and artists without an
    MBID cost no request."""
    atobe = _old_style_atobe(session)
    credit = get_or_create_artist_credit(session, [CreditPart(atobe, "跡部進一")])
    session.add(Artist(mbid=uuid.UUID(FLOATING_POINTS), name="Floating Points", sort_name="FP"))
    session.add(Artist(name="坂本龍一", sort_name="坂本龍一"))
    session.flush()
    mb, messages = MockMusicBrainz(), []
    assert backfill(session, mb, messages.append, dry_run=False) == 1
    session.expire_all()
    assert (atobe.name, atobe.sort_name, atobe.original_name) == (
        "Shinichi Atobe",
        "Atobe, Shinichi",
        "跡部進一",
    )
    assert credit.name == "跡部進一"
    assert RENAMED in messages
    assert _alias_lookups(mb) == [f"/ws/2/artist/{SHINICHI_ATOBE}"]
    mb.requests.clear()
    assert backfill(session, mb, messages.append, dry_run=False) == 0  # done: nothing to ask
    assert mb.requests == []


def test_backfill_takes_the_sort_name_only_if_not_in_latin_script(session: Session) -> None:
    atobe = _old_style_atobe(session, sort_name="跡部進一")
    backfill(session, MockMusicBrainz(), lambda _: None, dry_run=False)
    assert (atobe.name, atobe.sort_name) == ("Shinichi Atobe", "Atobe, Shinichi")


def test_backfill_dry_run_lists_the_renames_and_writes_nothing(session: Session) -> None:
    atobe = _old_style_atobe(session)
    session.commit()
    messages: list[str] = []
    assert backfill(session, MockMusicBrainz(), messages.append, dry_run=True) == 1
    assert RENAMED in messages
    session.expire_all()
    assert (atobe.name, atobe.original_name) == ("跡部進一", None)


@pytest.mark.parametrize(
    ("fields", "lookups"),
    [
        ({"name": "Atobe"}, 0),  # renamed in EP
        ({"name": "跡部 進一"}, 1),  # renamed in EP, in Japanese still
        ({"original_name": "跡部進一"}, 0),  # named so already
    ],
)
def test_backfill_leaves_an_artist_named_otherwise_alone(
    session: Session, fields: dict[str, str], lookups: int
) -> None:
    atobe = _old_style_atobe(session, **fields)
    before = (atobe.name, atobe.sort_name, atobe.original_name)
    mb = MockMusicBrainz()
    assert backfill(session, mb, lambda _: None, dry_run=False) == 0
    assert (atobe.name, atobe.sort_name, atobe.original_name) == before
    assert len(_alias_lookups(mb)) == lookups


class _Unavailable(MockMusicBrainz):
    def get_artist(self, mbid: uuid.UUID) -> MBArtist:
        raise MusicBrainzError("MusicBrainz request failed")


def test_backfill_keeps_the_name_when_musicbrainz_fails(session: Session) -> None:
    atobe = _old_style_atobe(session)
    messages: list[str] = []
    assert backfill(session, _Unavailable(), messages.append, dry_run=False) == 0
    assert (atobe.name, atobe.original_name) == ("跡部進一", None)
    assert any(m.startswith("aliases of artist '跡部進一' not read, name kept") for m in messages)
