"""The MusicBrainz recording and album of radio tracklist entries
(``ep.importers.radio_albums.AlbumFinder``), with real responses for real entries that
were not found before (``tests.mock_musicbrainz``: "Radio tracklist entries")."""

import uuid

from ep.importers.proposal import IncomingRadioEpisodeTrack, IncomingTrack
from ep.importers.radio_albums import AlbumFinder, _fits
from ep.metadata.musicbrainz import MBRecording, MBRelease
from tests.mock_musicbrainz import (
    ALL_I_WANT,
    AREA_GREEN_LIGHT,
    BLUE,
    FRAGMENTS_OF_THE_MORNING,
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
