"""Popularity (``ep.metadata.popularity``): which release of a release group, which of a
song's recordings, from ListenBrainz and Discogs (the mocks answer with counts recorded
2026-12-07)."""

import uuid

import pytest

from ep.importers.albums import AlbumFinder
from ep.importers.mb_releases import pick_release
from ep.importers.recordings import _rank
from ep.importers.youtube import most_listened
from ep.metadata.musicbrainz import MBRecording, MBRelease
from ep.metadata.popularity import NO_POPULARITY, Popularity, SharedCache, discogs_ids
from tests.mock_musicbrainz import (
    ALCHEMY,
    ALCHEMY_1988,
    STONE_CIRCLE,
    MockDiscogs,
    MockListenBrainz,
    MockMusicBrainz,
)

# The 2019 CD of "Alchemy": 25 listeners, in 148 collections.
ALCHEMY_2019 = "49b8b5dc-2333-47f3-9715-874ddfa9b635"


def stone_circle_releases() -> list[MBRelease]:
    """The releases of Third Ear Band's "Stone Circle", with their Discogs links."""
    return MockMusicBrainz().releases_of_recording(uuid.UUID(STONE_CIRCLE))


def picked(releases: list[MBRelease], popularity: Popularity) -> str:
    """The MBID of the release ``pick_release`` takes (one it must)."""
    release = pick_release(releases, {}, popularity=popularity)
    assert release is not None
    return str(release.id)


def test_release_links_to_discogs() -> None:
    releases = {str(release.id): release for release in stone_circle_releases()}
    assert discogs_ids(releases[ALCHEMY]) == [1064217]
    assert discogs_ids(releases["2f8acd6b-4108-4338-8bec-9540b388f427"]) == []  # none
    # A search hit says nothing of its links (``relations`` not asked for).
    assert MBRelease(id=uuid.uuid4(), title="x").relations is None


@pytest.mark.parametrize(
    ("sources", "chosen"),
    [
        # Neither: the oldest, the 1969 LP.
        ((), ALCHEMY),
        # ListenBrainz: the 1988 CD has 1,051 of the group's 1,076 listeners.
        (("listenbrainz",), ALCHEMY_1988),
        # Discogs: 721 have the LP, 148 the 2019 CD, 131 the 1988 CD.
        (("discogs",), ALCHEMY),
        # Both, each a share: 1988 (0.977 + 0.121) / 2 = 0.55 over 1969 (0 + 0.665) / 2.
        (("listenbrainz", "discogs"), ALCHEMY_1988),
    ],
)
def test_the_release_of_a_group_by_popularity(sources: tuple[str, ...], chosen: str) -> None:
    popularity = Popularity(
        MockListenBrainz() if "listenbrainz" in sources else None,
        MockDiscogs() if "discogs" in sources else None,
    )
    picked = pick_release(stone_circle_releases(), {}, popularity=popularity)
    assert picked is not None and str(picked.id) == chosen


def test_combined_scores() -> None:
    popularity = Popularity(MockListenBrainz(), MockDiscogs())
    in_group = [
        release
        for release in stone_circle_releases()
        if release.release_group is not None and release.release_group.title == "Alchemy"
    ]
    scores = {
        str(mbid): round(score, 3) for mbid, score in popularity.release_scores(in_group).items()
    }
    assert scores[ALCHEMY_1988] == round((1051 / 1076 + 131 / 1085) / 2, 3)
    assert scores[ALCHEMY] == round((0 + 721 / 1085) / 2, 3)
    assert scores[ALCHEMY_2019] == round((25 / 1076 + 148 / 1085) / 2, 3)


def test_discogs_asks_the_master_once() -> None:
    """The first linked release for its master, then the master's versions (one page);
    answers are kept (``SharedCache``) for the next ``Popularity``."""
    discogs, cache = MockDiscogs(), SharedCache()
    releases = stone_circle_releases()
    Popularity(None, discogs, cache).discogs_haves(releases)
    paths = [request.url.path for request in discogs.requests]
    # The 1969 LP (1064217) for master 86155, its versions; then the releases linked
    # that are not of it (Experiences, Les Cousins: 404 here, counted as none).
    assert paths[:2] == ["/releases/1064217", "/masters/86155/versions"]
    assert set(paths[2:]) == {"/releases/2275335", "/releases/29632984"}
    assert discogs.requests[1].url.params["per_page"] == "100"


def test_discogs_answers_are_shared() -> None:
    discogs, cache = MockDiscogs(), SharedCache()
    releases = [
        r for r in stone_circle_releases() if r.release_group and r.release_group.title == "Alchemy"
    ]
    first = Popularity(None, discogs, cache).discogs_haves(releases)
    asked = len(discogs.requests)
    assert Popularity(None, discogs, cache).discogs_haves(releases) == first
    assert len(discogs.requests) == asked


def test_a_source_that_fails_is_left_out() -> None:
    """Discogs down: reported once, not asked again; ListenBrainz alone decides."""
    discogs, reports = MockDiscogs(), []
    discogs.down = True
    popularity = Popularity(MockListenBrainz(), discogs, report=reports.append)
    releases = stone_circle_releases()
    assert picked(releases, popularity) == ALCHEMY_1988
    asked = len(discogs.requests)
    pick_release(releases, {}, popularity=popularity)
    assert len(discogs.requests) == asked
    assert len(reports) == 1 and reports[0].startswith("Discogs not answering")


def test_listenbrainz_down() -> None:
    listenbrainz = MockListenBrainz()
    listenbrainz.down = True
    popularity = Popularity(listenbrainz)
    assert popularity.recording_listeners([uuid.uuid4()]) is None
    assert picked(stone_circle_releases(), popularity) == ALCHEMY


def test_no_popularity_asks_nobody() -> None:
    assert NO_POPULARITY.recording_listeners([uuid.uuid4()]) is None
    assert NO_POPULARITY.release_scores(stone_circle_releases()) == {}


def test_recordings_that_fit_alike_most_listened_first() -> None:
    """Of a song's recordings that fit the text alike, the most listened to first;
    a better fit still comes first."""
    a, b = (MBRecording(id=uuid.uuid4(), title="Song") for _ in range(2))
    assert (
        sorted([(a, 100.0, 3), (b, 100.0, 500)], key=lambda h: _rank(h[0], h[1], None, h[2]))[0][0]
        == b
    )
    assert (
        sorted([(a, 100.0, 3), (b, 95.0, 500)], key=lambda h: _rank(h[0], h[1], None, h[2]))[0][0]
        == a
    )


@pytest.mark.parametrize(
    ("counts", "taken"),
    [
        ((900, 200), 0),  # 4.5 times as many
        ((900, 400), None),  # not 3 times as many: ask
        ((99, 0), None),  # too few listeners
        ((100,), 0),  # the only one, known enough
        ((0, 0), None),
    ],
)
def test_youtube_takes_the_recording_people_know(
    counts: tuple[int, ...], taken: int | None
) -> None:
    hits = [MBRecording(id=uuid.uuid4(), title="Song") for _ in counts]
    listeners = {hit.id: count for hit, count in zip(hits, counts, strict=True)}
    found = most_listened(list(reversed(hits)), listeners)
    assert (found[1] if found else None) == (hits[taken] if taken is not None else None)


def test_album_finder_takes_the_popular_release() -> None:
    """A radio entry's album (``AlbumFinder``): of the group, the release most listened to
    and collected, by the links its releases browse gives."""
    musicbrainz = MockMusicBrainz()
    popularity = Popularity(MockListenBrainz(), MockDiscogs())
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {}, popularity=popularity)
    recording = MBRecording(id=uuid.UUID(STONE_CIRCLE), title="Stone Circle")
    chosen = finder._pick(recording, finder.library_releases)
    assert chosen is not None and str(chosen.id) == ALCHEMY_1988
    without = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    chosen = without._pick(recording, without.library_releases)
    assert chosen is not None and str(chosen.id) == ALCHEMY
