"""The MusicBrainz recording and album of radio tracklist entries
(``ep.importers.radio_albums.AlbumFinder``), with real responses for real entries that
were not found before (``tests.mock_musicbrainz``: "Radio tracklist entries")."""

import uuid

import pytest

from ep.importers.proposal import IncomingRadioEpisodeTrack, IncomingTrack
from ep.importers.radio_albums import AlbumFinder, _fits
from ep.metadata.musicbrainz import MBRecording, MBRelease
from tests.mock_musicbrainz import (
    ALL_I_WANT,
    AM_I_THE_DRAMA,
    AREA_GREEN_LIGHT,
    BENEDICTUS,
    BLUE,
    FRAGMENTS_OF_THE_MORNING,
    GRAVE_NEW_WORLD,
    HAZE_WITH_NO_HAZE,
    PRINCIPAL,
    PROJECTIONS_COLLE_REMIX,
    SOUNDSCAPE_1_SURROUND,
    TIME_FOREST,
    TRAGIC_MAGIC,
    MockMusicBrainz,
)


def _entry(
    artist: str, title: str, played_s: int | None = None
) -> tuple[IncomingRadioEpisodeTrack, IncomingTrack]:
    entry = IncomingRadioEpisodeTrack(
        position=1, track_key="entry", artist_text=artist, title_text=title
    )
    track = IncomingTrack(
        key="entry",
        medium_key=None,
        position=1,
        title=title,
        credit=[],
        min_length_ms=played_s * 1000 if played_s is not None else None,
    )
    return entry, track


def _album(
    artist: str, title: str, played_s: int | None = None
) -> tuple[MBRelease, MBRecording] | None:
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    return finder.album(*_entry(artist, title, played_s))


def test_shorter_recording_than_played_fits() -> None:
    """NTS's detected duration runs up to the next entry (talk, crossfades): Area's
    "Green Light" played 239 s, its recordings are 225 s and 226.6 s long."""
    found = _album("Area", "Green Light", played_s=239)
    assert found is not None
    release, recording = found
    assert (release.id, recording.id) == (
        uuid.UUID(FRAGMENTS_OF_THE_MORNING),
        uuid.UUID(AREA_GREEN_LIGHT),
    )


def test_continuous_mix_is_not_the_track() -> None:
    """ "Still My World" is not "Still My World (Continuous mix)" (2167 s): not by its
    title, and a recording that long is not what played for 400 s."""
    assert _album("Two Lone Swordsmen", "Still My World", played_s=400) is None
    assert _album("Two Lone Swordsmen", "Still My World") is None
    [mix] = MockMusicBrainz().search_recordings(
        'recording:"Still My World" AND artist:"Two Lone Swordsmen"'
    )
    entry, _ = _entry("Two Lone Swordsmen", "Still My World")
    same_title = mix.model_copy(update={"title": "Still My World"})
    assert _fits(entry, same_title, None)
    assert _fits(entry, same_title, 1_200_000)
    assert not _fits(entry, same_title, 400_000)


def test_recording_on_a_studio_album_is_tried_first() -> None:
    """Joni Mitchell's "All I Want": the first hits are bootleg and live recordings of
    it, the one on "Blue" is the 9th. The releases the search gives with each hit put
    it first: its releases are the only ones asked for."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = finder.album(*_entry("Joni Mitchell", "All I Want", played_s=230))
    assert found is not None
    release, recording = found
    assert (release.id, recording.id) == (uuid.UUID(BLUE), uuid.UUID(ALL_I_WANT))
    assert len(musicbrainz.requests) == 3  # the search, the releases, the release


@pytest.mark.parametrize(
    ("artist", "title", "recording", "release"),
    [
        # Several artists: searched for each ("Mary Lattimore & Julianna Barwick").
        (
            "Julianna Barwick, Mary Lattimore",
            "Haze With No Haze",
            HAZE_WITH_NO_HAZE,
            TRAGIC_MAGIC,
        ),
        # "Strawbs" on MusicBrainz; of 14 recordings, the one on the oldest album.
        ("The Strawbs", "Benedictus", BENEDICTUS, GRAVE_NEW_WORLD),
        # Credited 吉村弘: found by the artist whose alias the station's text is.
        ("Hiroshi Yoshimura", "Time Forest", TIME_FOREST, SOUNDSCAPE_1_SURROUND),
        # The featured artist out of the title: "Cardi B feat. Janet Jackson".
        ("Cardi B", "Principal (feat. Janet Jackson)", PRINCIPAL, AM_I_THE_DRAMA),
    ],
)
def test_searches_beyond_the_station_text(
    artist: str, title: str, recording: str, release: str
) -> None:
    found = _album(artist, title)
    assert found is not None
    assert (found[1].id, found[0].id) == (uuid.UUID(recording), uuid.UUID(release))


def test_remix_is_not_the_original() -> None:
    """ "Projections (Colle Remix)" is found as the remix (on a remix EP only: no
    album), never as the original "Projections"."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    entry, track = _entry("Maria Somerville, Colle", "Projections (Colle Remix)")
    assert [hit.id for hit in finder._recordings(entry, track, None)] == [
        uuid.UUID(PROJECTIONS_COLLE_REMIX)
    ]
    assert finder.album(entry, track) is None
    originals = musicbrainz.search_recordings(
        'recording:"Projections" AND artist:"Maria Somerville"'
    )
    assert {hit.title for hit in originals} == {"Projections", "Projections (Colle remix)"}
    for hit in originals:
        assert _fits(entry, hit, None) == (hit.id == uuid.UUID(PROJECTIONS_COLLE_REMIX))


def test_title_only_search_needs_the_artist() -> None:
    """Nothing by the station's artist: the last search, by title only, finds other
    artists' "Still My World"s, and none of them fits."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    assert finder.album(*_entry("Two Lone Swordsmen", "Still My World")) is None
    assert [request.url.params["query"] for request in musicbrainz.requests] == [
        'recording:"Still My World" AND artist:"Two Lone Swordsmen"',
        '"Two Lone Swordsmen"',  # an artist search: no other artist by that alias
        'recording:"Still My World"',
    ]
