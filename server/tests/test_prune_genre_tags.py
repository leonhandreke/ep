"""``scripts/prune_genre_tags.py``: release groups imported before imports left out the
MusicBrainz genres few people voted for lose them."""

import uuid
from datetime import timedelta

import pytest
from sqlmodel import Session, col, select

import ep.importers.musicbrainz
from ep.importers.musicbrainz import import_release
from ep.models import EntityTag, EntityType, ReleaseGroup, Tag
from ep.notes.tags import add_imported_tags, tag_entity
from scripts.prune_genre_tags import prune
from tests.mock_musicbrainz import PROMISES_RELEASE, MockMusicBrainz


def _tag_names(session: Session, release_group: ReleaseGroup) -> set[str]:
    return set(
        session.exec(
            select(Tag.name)
            .join(EntityTag, col(EntityTag.tag_id) == Tag.id)
            .where(EntityTag.entity_id == release_group.id)
        ).all()
    )


def test_prune_removes_the_imported_genres_few_voted_for(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With genres needing a quarter of the top's votes (at the real 20% Promises keeps
    all of them), the release group of "Promises", imported the old way, also has ambient,
    instrumental and instrumental jazz (one vote each, against 5 for jazz). The first two
    go; instrumental jazz, added by hand a day later, stays, as do the voted genres and
    Bandcamp's tag. "ambient" is on nothing then and is deleted, "instrumental" is still
    on another release group. A release group whose release MusicBrainz no longer has is
    skipped."""
    monkeypatch.setattr(ep.importers.musicbrainz, "GENRE_MIN_PERCENT", 25)
    musicbrainz = MockMusicBrainz()
    promises = import_release(
        session, musicbrainz.get_release(uuid.UUID(PROMISES_RELEASE)), tags=["spiritual jazz"]
    )
    add_imported_tags(session, EntityType.release_group, promises.id, ["ambient", "instrumental"])
    tag_entity(session, EntityType.release_group, promises.id, "instrumental jazz")
    by_hand = session.exec(
        select(EntityTag)
        .join(Tag, col(Tag.id) == EntityTag.tag_id)
        .where(Tag.name == "instrumental jazz")
    ).one()
    by_hand.created_at = promises.created_at + timedelta(days=1)
    other = ReleaseGroup(
        title="Gone", artist_credit_id=promises.artist_credit_id, type=promises.type
    )
    other.mbid, other.release_mbid = uuid.uuid4(), uuid.uuid4()
    session.add(other)
    session.flush()
    tag_entity(session, EntityType.release_group, other.id, "instrumental")

    lines = prune(session, musicbrainz)

    assert lines == [
        f"skipped 'Gone' ({other.id}): release not on MusicBrainz",
        f"'Promises' ({promises.id}): ambient, instrumental",
        "2 tags removed, 2 release groups looked up; tags left on nothing, deleted: ambient",
    ]
    assert _tag_names(session, promises) == {
        "electronic",
        "instrumental jazz",
        "jazz",
        "modern classical",
        "spiritual jazz",
        "third stream",
    }
    assert _tag_names(session, other) == {"instrumental"}
    assert session.exec(select(Tag).where(Tag.name == "ambient")).first() is None
    # Nothing left to do on a second run.
    assert prune(session, MockMusicBrainz())[-2:] == [
        f"skipped 'Gone' ({other.id}): release not on MusicBrainz",
        "0 tags removed, 2 release groups looked up; tags left on nothing, deleted: none",
    ]
