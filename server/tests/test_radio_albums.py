"""The MusicBrainz recording and album of radio tracklist entries
(``ep.importers.radio_albums.AlbumFinder``), with real responses for real entries that
were not found before (``tests.mock_musicbrainz``: "Radio tracklist entries")."""

import uuid

import pytest

from ep.importers.proposal import IncomingRadioEpisodeTrack, IncomingTrack
from ep.importers.radio_albums import AlbumFinder, _fits
from ep.metadata.musicbrainz import MBRecording, MBRelease
from ep.models import MusicBrainzLookup
from tests.mock_musicbrainz import (
    ALL_I_WANT,
    AM_I_THE_DRAMA,
    AREA_GREEN_LIGHT,
    BENEDICTUS,
    BLUE,
    FRAGMENTS_OF_THE_MORNING,
    GRAVE_NEW_WORLD,
    HAZE_WITH_NO_HAZE,
    LISTEN_HE_WHO_VENTURES,
    MISSA_HUMANA,
    PRINCIPAL,
    PROJECTIONS_COLLE_REMIX,
    SOUNDSCAPE_1_SURROUND,
    TANTRIC_SONGS,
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
    artist: str,
    title: str,
    played_s: int | None = None,
    musicbrainz: MockMusicBrainz | None = None,
) -> tuple[MBRelease, MBRecording] | None:
    """The album found for the entry and its recording, if any."""
    musicbrainz = musicbrainz or MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = finder.lookup(*_entry(artist, title, played_s))
    if found.release is None:
        return None
    assert found.recording is not None
    return found.release, found.recording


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
    found = _album("Joni Mitchell", "All I Want", played_s=230, musicbrainz=musicbrainz)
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
    found = finder.lookup(entry, track)
    assert found.recording is not None and found.release is None
    assert found.recording.id == uuid.UUID(PROJECTIONS_COLLE_REMIX)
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
    assert _album("Two Lone Swordsmen", "Still My World", musicbrainz=musicbrainz) is None
    assert [request.url.params["query"] for request in musicbrainz.requests] == [
        'recording:"Still My World" AND artist:"Two Lone Swordsmen"',
        '"Two Lone Swordsmen"',  # an artist search: no other artist by that alias
        'recording:"Still My World"',
    ]


def test_compilation_of_the_artist_when_no_studio_release() -> None:
    """Popol Vuh's "Listen He Who Ventures" is only on compilations: the oldest one
    credited to Popol Vuh, found by search or given by MBID (then the recording's
    credit is looked up to know whose compilation it is)."""
    found = _album("Popol Vuh", "Listen He Who Ventures")
    assert found is not None
    assert (found[0].id, found[1].id) == (
        uuid.UUID(TANTRIC_SONGS),
        uuid.UUID(LISTEN_HE_WHO_VENTURES),
    )
    assert found[0].release_group is not None
    assert found[0].release_group.secondary_types == ["Compilation"]

    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    entry, track = _entry("Popol Vuh", "Listen He Who Ventures")
    by_mbid = finder.lookup(entry, track, uuid.UUID(LISTEN_HE_WHO_VENTURES))
    assert by_mbid.release is not None and by_mbid.release.id == uuid.UUID(TANTRIC_SONGS)
    assert [request.url.path for request in musicbrainz.requests] == [
        "/ws/2/release",  # its releases
        f"/ws/2/recording/{LISTEN_HE_WHO_VENTURES}",  # its credit
        f"/ws/2/release/{TANTRIC_SONGS}",
    ]


def test_recording_found_without_an_album() -> None:
    """Dolly Collins' "Missa Humana (excerpt)" is only on a Various Artists
    compilation, which is not added (it would bring every other artist's recordings):
    the recording is found all the same."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = finder.lookup(*_entry("Dolly Collins", "Missa Humana (excerpt)"))
    assert found.release is None
    assert found.recording is not None and found.recording.id == uuid.UUID(MISSA_HUMANA)


@pytest.mark.parametrize(
    ("artist", "title", "played_s", "outcome", "detail"),
    [
        (
            "Julianna Barwick, Mary Lattimore",
            "Haze With No Haze",
            None,
            MusicBrainzLookup.album,
            "search by title and each artist: Haze With No Haze — Mary Lattimore & "
            f"Julianna Barwick ({HAZE_WITH_NO_HAZE}), on Tragic Magic — Mary Lattimore & "
            "Julianna Barwick",
        ),
        (
            "Dolly Collins",
            "Missa Humana (excerpt)",
            None,
            MusicBrainzLookup.no_album,
            "search by title and artist: Missa Humana (excerpt) — Dolly Collins "
            f"({MISSA_HUMANA}), on no release to add",
        ),
        # Both recordings are more than twice as long as 60 s.
        (
            "Area",
            "Green Light",
            60,
            MusicBrainzLookup.rejected,
            "3 lookups, 2 recordings, none fits (duration 2)",
        ),
        (
            "Two Lone Swordsmen",
            "Still My World",
            None,
            MusicBrainzLookup.rejected,
            "3 lookups, 5 recordings, none fits (artist 3, title 1, score 1)",
        ),
        ("Aedis", "Salt Echoes", None, MusicBrainzLookup.no_hits, "3 lookups, no hits"),
        (
            "[unknown]",
            "Salt Echoes",
            None,
            MusicBrainzLookup.not_searchable,
            "unknown artist or title",
        ),
    ],
)
def test_lookup_outcome(
    artist: str, title: str, played_s: int | None, outcome: MusicBrainzLookup, detail: str
) -> None:
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = finder.lookup(*_entry(artist, title, played_s))
    assert (found.outcome, found.detail) == (outcome, detail)
