"""The MusicBrainz recording and album of radio tracklist entries
(``ep.importers.radio_albums.AlbumFinder``), with real responses for real entries that
were not found before (``tests.mock_musicbrainz``: "Radio tracklist entries")."""

import uuid
from pathlib import Path

import pytest

from ep import fingerprint
from ep.importers.albums import AlbumFinder, Lookup
from ep.importers.fingerprints import Fingerprints
from ep.importers.proposal import IncomingRadioEpisodeTrack, IncomingTrack
from ep.importers.radio_albums import entry_query, lookup_entry
from ep.importers.recordings import fits
from ep.metadata import acoustid
from ep.metadata.acoustid import AcoustId
from ep.metadata.musicbrainz import MBRecording, MBRelease, RateLimiter
from ep.models import MusicBrainzLookup
from tests.mock_acoustid import MockAcoustId, fake_fpcalc, fixture
from tests.mock_musicbrainz import (
    ALL_GONE,
    ALL_I_WANT,
    AM_I_THE_DRAMA,
    AREA_GREEN_LIGHT,
    AREA_GREEN_LIGHT_COMPILATION,
    ASTRO_TURF,
    BENEDICTUS,
    BLUE,
    CUCURRUCUCU,
    CUCURRUCUCU_IGLESIAS,
    DORIS,
    FIND_ME,
    FRAGMENTS_OF_THE_MORNING,
    GRAVE_NEW_WORLD,
    HABLE_CON_ELLA,
    HAZE_WITH_NO_HAZE,
    LISTEN_HE_WHO_VENTURES,
    MISSA_HUMANA,
    PRINCIPAL,
    PROJECTIONS_COLLE_REMIX,
    REST_HERE,
    SCARLET,
    SOUNDSCAPE_1_SURROUND,
    TANTRIC_SONGS,
    TIME_FOREST,
    TRAGIC_MAGIC,
    WORLDS_APART,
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
    found = lookup_entry(finder, *_entry(artist, title, played_s))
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
    entry, track = _entry("Two Lone Swordsmen", "Still My World")
    same_title = mix.model_copy(update={"title": "Still My World"})
    assert fits(entry_query(entry, track), same_title, None)
    assert fits(entry_query(entry, track), same_title, 1_200_000)
    assert not fits(entry_query(entry, track), same_title, 400_000)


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
    found = lookup_entry(finder, entry, track)
    assert found.recording is not None and found.release is None
    assert found.recording.id == uuid.UUID(PROJECTIONS_COLLE_REMIX)
    originals = musicbrainz.search_recordings(
        'recording:"Projections" AND artist:"Maria Somerville"'
    )
    assert {hit.title for hit in originals} == {"Projections", "Projections (Colle remix)"}
    for hit in originals:
        assert fits(entry_query(entry, track), hit, None) == (
            hit.id == uuid.UUID(PROJECTIONS_COLLE_REMIX)
        )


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
    credited to Popol Vuh, found by search or given by MBID (then the recording, looked
    up first to check it fits the station's text, gives the credit that says whose
    compilation it is)."""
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
    by_mbid = lookup_entry(finder, entry, track, uuid.UUID(LISTEN_HE_WHO_VENTURES))
    assert by_mbid.release is not None and by_mbid.release.id == uuid.UUID(TANTRIC_SONGS)
    assert [request.url.path for request in musicbrainz.requests] == [
        f"/ws/2/recording/{LISTEN_HE_WHO_VENTURES}",  # it fits; its credit
        "/ws/2/release",  # its releases
        f"/ws/2/release/{TANTRIC_SONGS}",
    ]


def test_given_mbid_that_does_not_fit_the_text() -> None:
    """NTS gave Caetano Veloso's "Cucurrucucú Paloma" a recording credited to Alberto
    Iglesias, only on a promo compilation: not the entry's, as the search finds one
    that fits (on the soundtrack "Hable con ella"); the detail names the given one. A
    given MBID that fits is taken as before (Popol Vuh's, above)."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    entry, track = _entry("Caetano Veloso", "Cucurrucucú Paloma", 220)
    found = lookup_entry(finder, entry, track, uuid.UUID(CUCURRUCUCU_IGLESIAS))
    assert found.outcome is MusicBrainzLookup.album
    assert found.recording is not None and found.recording.id == uuid.UUID(CUCURRUCUCU)
    assert found.release is not None and found.release.id == uuid.UUID(HABLE_CON_ELLA)
    assert found.replaced_mbid == uuid.UUID(CUCURRUCUCU_IGLESIAS)
    assert found.detail.endswith(
        "; not the given MBID's recording Cucurrucucú paloma — Alberto Iglesias "
        f"({CUCURRUCUCU_IGLESIAS}) (artist), which does not fit the station's text"
    )


def test_given_mbid_that_does_not_fit_is_taken_without_another() -> None:
    """A given MBID that does not fit the station's text is still taken when nothing
    else is found (here the search's recording is one a person rejected): a translated
    title is no reason to lose it. The detail says it does not fit."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    entry, track = _entry("Caetano Veloso", "Cucurrucucú Paloma", 220)
    found = lookup_entry(
        finder, entry, track, uuid.UUID(CUCURRUCUCU_IGLESIAS), exclude={uuid.UUID(CUCURRUCUCU)}
    )
    assert found.outcome is MusicBrainzLookup.no_album  # only on a promo compilation
    assert found.recording is not None
    assert found.recording.id == uuid.UUID(CUCURRUCUCU_IGLESIAS)
    assert found.replaced_mbid is None
    assert found.detail.startswith(f"by MBID: Cucurrucucú Paloma ({CUCURRUCUCU_IGLESIAS})")
    assert "; though the given MBID's recording" in found.detail


def test_recording_found_without_an_album() -> None:
    """Dolly Collins' "Missa Humana (excerpt)" is only on a Various Artists
    compilation, which is not added (it would bring every other artist's recordings):
    the recording is found all the same."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = lookup_entry(finder, *_entry("Dolly Collins", "Missa Humana (excerpt)"))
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
    found = lookup_entry(finder, *_entry(artist, title, played_s))
    assert (found.outcome, found.detail) == (outcome, detail)


# Near misses: radio gives up on them (no candidates for review, the user's decision),
# the outcome and detail say why.


@pytest.mark.parametrize(
    ("artist", "title", "played_s", "outcome"),
    [
        # Both recordings fit the text but are too long for 60 s.
        ("Area", "Green Light", 60, MusicBrainzLookup.rejected),
        # Only the continuous mix of that title, by the artist.
        ("Two Lone Swordsmen", "Still My World", None, MusicBrainzLookup.rejected),
        ("Aedis", "Salt Echoes", None, MusicBrainzLookup.no_hits),
    ],
)
def test_near_misses_give_up(
    artist: str, title: str, played_s: int | None, outcome: MusicBrainzLookup
) -> None:
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = lookup_entry(finder, *_entry(artist, title, played_s))
    assert found.recording is None and found.release is None
    assert found.outcome is outcome
    assert not hasattr(found, "candidates")


# The station's exact text and one recording: taken whatever the entry played (the
# radio played a snippet), unless it is a long-form piece. Real cases (recorded
# 2026-12-02).


@pytest.mark.parametrize(
    ("artist", "title", "played_s", "recording", "album"),
    [
        ("Gustavo Santaolalla", "All Gone (No Escape)", 10, ALL_GONE, "The Last of Us"),
        ("Felicity J Lord", "Astro Turf", 16, ASTRO_TURF, "FJL"),
        # Two recordings by the band: the one credited as the station has it (3:39, not
        # the album's "The Tobacconists" of 4:43).
        ("The Tobacconists!", "Doris", 22, DORIS, "The Route"),
        ("Car Culture", "Rest Here", 64, REST_HERE, "Rest Here"),
        ("Paul Haig", "Find Me", 60, FIND_ME, "Cinematique 3"),
        # On no release to add (a DJ mix of other artists' tracks; a release without
        # status): the MBID without an album.
        ("Phil Angotti", "World's Apart", None, WORLDS_APART, None),
        ("Gyeongsu & June", "Scarlet", 20, SCARLET, None),
    ],
)
def test_exact_text_whatever_played(
    artist: str, title: str, played_s: int | None, recording: str, album: str | None
) -> None:
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = lookup_entry(finder, *_entry(artist, title, played_s))
    assert found.recording is not None and found.recording.id == uuid.UUID(recording)
    if album is None:
        assert found.outcome is MusicBrainzLookup.no_album and found.release is None
        assert found.detail.endswith("on no release to add")
    else:
        assert found.outcome is MusicBrainzLookup.album
        assert found.release is not None and found.release.title == album


def test_exact_text_of_a_long_piece_is_not_a_snippet() -> None:
    """Brian Eno's "Thursday Afternoon" (61 min) played for 0:11: several recordings
    are the exact text; one alone is still longer than ``MAX_EXACT_LENGTH_MS``."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = lookup_entry(finder, *_entry("Brian Eno", "Thursday Afternoon", 11))
    assert (found.outcome, found.recording) == (MusicBrainzLookup.rejected, None)

    class _OneOnly(MockMusicBrainz):
        def search_recordings(self, query: str, limit: int = 25) -> list[MBRecording]:
            return [h for h in super().search_recordings(query, limit) if h.length == 3535641]

    musicbrainz = _OneOnly()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = lookup_entry(finder, *_entry("Brian Eno", "Thursday Afternoon", 11))
    assert (found.outcome, found.recording) == (MusicBrainzLookup.rejected, None)
    assert "duration" in found.detail


def test_exact_text_needs_one_recording() -> None:
    """Two recordings of "Green Light" are Area's exact text: 60 s of it takes neither,
    nor the other once one is rejected by a person."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    exclude = {uuid.UUID(AREA_GREEN_LIGHT)}
    for excluded in (set(), exclude):
        found = lookup_entry(finder, *_entry("Area", "Green Light", 60), exclude=excluded)
        assert (found.outcome, found.recording) == (MusicBrainzLookup.rejected, None)


def test_rejected_recordings_are_neither_taken_nor_offered() -> None:
    """A recording a person said the entry is not: never its recording."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    green_light = uuid.UUID(AREA_GREEN_LIGHT)
    found = lookup_entry(finder, *_entry("Area", "Green Light", 239), exclude={green_light})
    assert found.recording is not None and found.recording.id != green_light
    found = lookup_entry(finder, *_entry("Area", "Green Light", 60), exclude={green_light})
    assert found.recording is None and "dismissed 1" in found.detail
    entry, track = _entry("Area", "Green Light", 239)
    track.mbid = green_light  # given by MBID: not taken either
    assert lookup_entry(finder, entry, track, exclude={green_light}).recording != green_light


# Fingerprints (AcoustID): ``tests.mock_acoustid``, fingerprints faked by window.

# The fingerprint of the default window of a slice from 0 to 239 s (0-120 s).
GREEN_LIGHT_PRINT = "FP@0.000+120.000"


def _fingerprinted(
    artist: str,
    title: str,
    mock: MockAcoustId,
    monkeypatch: pytest.MonkeyPatch,
    musicbrainz: MockMusicBrainz | None = None,
) -> tuple[Lookup, Fingerprints, list[str]]:
    """The lookup of an entry played from 0 to 239 s whose slice is fingerprinted, the
    fingerprints and the job log."""
    monkeypatch.setattr(fingerprint, "run_pipeline", fake_fpcalc)
    musicbrainz = musicbrainz or MockMusicBrainz()
    log: list[str] = []
    client = AcoustId("key", transport=mock.transport, limiter=RateLimiter(0))
    prints = Fingerprints(client, lambda _: Path("/episode.opus"), lambda m, _: log.append(m))
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {}, prints)
    entry, track = _entry(artist, title, 239)
    entry.start_ms, entry.end_ms = 0, 239_000
    return lookup_entry(finder, entry, track), prints, log


def test_fingerprint_that_fits_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fingerprint's recordings that fit the station's text, at the lower bar (a
    misspelt title), studio album first (the compilation recording scores higher on
    AcoustID): the album, without a search."""
    mock = MockAcoustId({GREEN_LIGHT_PRINT: "lookup_area_green_light"})
    musicbrainz = MockMusicBrainz()
    found, _, _ = _fingerprinted("Area", "Green Lights", mock, monkeypatch, musicbrainz)
    assert found.outcome is MusicBrainzLookup.album
    assert found.recording is not None and found.release is not None
    assert (found.recording.id, found.release.id) == (
        uuid.UUID(AREA_GREEN_LIGHT),
        uuid.UUID(FRAGMENTS_OF_THE_MORNING),
    )
    assert found.detail.startswith("by fingerprint at 0:00-2:00, score 0.87: Green Light — Area")
    assert [lookup["duration"] for lookup in mock.lookups] == ["239"]
    # The releases of the recording and the release: no recording search.
    assert [request.url.path for request in musicbrainz.requests] == [
        "/ws/2/release",
        f"/ws/2/release/{FRAGMENTS_OF_THE_MORNING}",
    ]


@pytest.mark.parametrize(
    ("artist", "title", "why"),
    [
        ("Fine", "Goodbye Brain", "artist"),  # another artist
        ("Area", "Luce Verde", "title"),  # a translated title: not taken either
    ],
)
def test_fingerprint_that_contradicts_the_text(
    artist: str, title: str, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A strong fingerprint match whose title or artist does not fit the station's text
    is not taken: the text searches go on, and without anything found the outcome names
    the recordings."""
    mock = MockAcoustId({GREEN_LIGHT_PRINT: "lookup_area_green_light"})
    found, _, _ = _fingerprinted(artist, title, mock, monkeypatch)
    assert (found.outcome, found.recording, found.release) == (
        MusicBrainzLookup.fingerprint_mismatch,
        None,
        None,
    )
    assert found.detail.startswith(
        f"by fingerprint at 0:00-2:00: Green Light — Area ({AREA_GREEN_LIGHT_COMPILATION}) "
        f"(score 0.93, {why}); Green Light — Area ({AREA_GREEN_LIGHT}) (score 0.87, {why}), "
        "which do not fit the station's text; then "
    )


def test_no_fingerprint_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """No match: the text searches as before, the detail says so."""
    found, _, _ = _fingerprinted("Area", "Green Light", MockAcoustId(), monkeypatch)
    assert found.outcome is MusicBrainzLookup.album
    assert found.detail.startswith("search by title and artist: Green Light — Area")
    assert found.detail.endswith("(by fingerprint at 0:00-2:00: no match on AcoustID)")


@pytest.mark.parametrize("status", [503, 400])
def test_fingerprints_off(status: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """AcoustID down (after the client's retries) or refusing the key: fingerprints are
    off for the rest of the job (logged once), the text searches go on."""
    monkeypatch.setattr(acoustid, "sleep", lambda seconds: None)
    mock = MockAcoustId({GREEN_LIGHT_PRINT: "lookup_area_green_light"})
    mock.status = status
    mock.body = fixture("error_invalid_key") if status == 400 else None
    found, prints, log = _fingerprinted("Area", "Green Light", mock, monkeypatch)
    assert found.outcome is MusicBrainzLookup.album
    assert found.detail.startswith("search by title and artist")
    assert prints.off is not None and len(log) == 1 and "fingerprints off" in log[0]
    asked = len(mock.lookups)
    entry, track = _entry("Area", "Green Light", 239)
    entry.start_ms, entry.end_ms = 0, 239_000
    assert prints.lookup(entry_query(entry, track).audio) is None and len(mock.lookups) == asked
