"""The MusicBrainz recording and album of radio tracklist entries
(``ep.importers.radio_albums.AlbumFinder``), with real responses for real entries that
were not found before (``tests.mock_musicbrainz``: "Radio tracklist entries")."""

import uuid
from pathlib import Path

import pytest

from ep import fingerprint
from ep.importers.proposal import IncomingRadioEpisodeTrack, IncomingTrack
from ep.importers.radio_albums import AlbumFinder, Lookup, SliceFingerprints, _fits
from ep.metadata import acoustid
from ep.metadata.acoustid import AcoustId
from ep.metadata.musicbrainz import MBRecording, MBRelease, RateLimiter
from ep.models import MatchCandidateReason, MusicBrainzLookup
from tests.mock_acoustid import MockAcoustId, fake_fpcalc, fixture
from tests.mock_musicbrainz import (
    ALL_I_WANT,
    AM_I_THE_DRAMA,
    AREA_GREEN_LIGHT,
    AREA_GREEN_LIGHT_COMPILATION,
    BENEDICTUS,
    BLUE,
    FRAGMENTS_OF_THE_MORNING,
    GRAVE_NEW_WORLD,
    HAZE_WITH_NO_HAZE,
    LISTEN_HE_WHO_VENTURES,
    MISSA_HUMANA,
    MOVEMENT_1_DJ_MIX,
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
    if outcome in (MusicBrainzLookup.album, MusicBrainzLookup.no_album):
        assert not found.candidates  # found for sure: nothing to review


# Candidates for review: the near misses of a lookup that took nothing for sure.


@pytest.mark.parametrize(
    ("artist", "title", "played_s", "expected"),
    [
        # Both recordings fit the text but are too long for 60 s: the album's is
        # addable, the compilation's (Various Artists) is not.
        (
            "Area",
            "Green Light",
            60,
            [
                (AREA_GREEN_LIGHT_COMPILATION, "duration", "3:45 long, played about 1:00", False),
                (AREA_GREEN_LIGHT, "duration", "3:47 long, played about 1:00", True),
            ],
        ),
        # The only fitting hit is on a DJ mix only (no MBID taken), then a partial
        # title and a hit MusicBrainz scored low.
        (
            "Floating Points & Pharoah Sanders",
            "Movement 1",
            None,
            [
                (
                    MOVEMENT_1_DJ_MIX,
                    "unsure",
                    "on no release to add (live, a DJ mix, other artists' compilation)",
                    False,
                ),
                ("58d23770-0b0a-4a12-898d-4bff14f9a185", "title", "title fits 80", True),
                (
                    "37cc6da3-808a-460b-b09e-6f8e49311252",
                    "score",
                    "MusicBrainz search score 89, title fits 69",
                    True,
                ),
            ],
        ),
        # Only the continuous mix of that title, by the artist.
        (
            "Two Lone Swordsmen",
            "Still My World",
            None,
            [("c6560aa7-45cc-476f-90da-44a49fd057e1", "title", "title fits 65", True)],
        ),
        ("Aedis", "Salt Echoes", None, []),
    ],
)
def test_near_misses_are_candidates(
    artist: str, title: str, played_s: int | None, expected: list[tuple[str, str, str, bool]]
) -> None:
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    found = finder.lookup(*_entry(artist, title, played_s))
    assert found.recording is None
    assert [
        (str(c.recording_mbid), c.reason.value, c.reason_detail, c.release_addable)
        for c in found.candidates
    ] == expected
    assert all(c.found_by == "search by title and artist" for c in found.candidates)


def test_candidates_cost_no_requests() -> None:
    """The candidates' releases are those the searches gave (or were looked up): the
    lookup's three searches are all the requests."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    assert finder.lookup(*_entry("Area", "Green Light", 60)).candidates
    assert [request.url.path for request in musicbrainz.requests] == [
        "/ws/2/recording",
        "/ws/2/artist",
        "/ws/2/recording",
    ]


def test_rejected_recordings_are_neither_taken_nor_offered() -> None:
    """A recording a person said the entry is not: never its recording, nor a candidate."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    green_light = uuid.UUID(AREA_GREEN_LIGHT)
    found = finder.lookup(*_entry("Area", "Green Light", 239), exclude={green_light})
    assert found.recording is not None and found.recording.id != green_light
    found = finder.lookup(*_entry("Area", "Green Light", 60), exclude={green_light})
    assert [c.recording_mbid for c in found.candidates] == [uuid.UUID(AREA_GREEN_LIGHT_COMPILATION)]
    entry, track = _entry("Area", "Green Light", 239)
    track.mbid = green_light  # given by MBID: not taken either
    assert finder.lookup(entry, track, exclude={green_light}).recording != green_light


# Fingerprints (AcoustID): ``tests.mock_acoustid``, fingerprints faked by window.

# The fingerprint of the default window of a slice from 0 to 239 s (0-120 s).
GREEN_LIGHT_PRINT = "FP@0.000+120.000"


def _fingerprinted(
    artist: str,
    title: str,
    mock: MockAcoustId,
    monkeypatch: pytest.MonkeyPatch,
    musicbrainz: MockMusicBrainz | None = None,
) -> tuple[Lookup, SliceFingerprints, list[str]]:
    """The lookup of an entry played from 0 to 239 s whose slice is fingerprinted, the
    fingerprints and the job log."""
    monkeypatch.setattr(fingerprint, "run_pipeline", fake_fpcalc)
    musicbrainz = musicbrainz or MockMusicBrainz()
    log: list[str] = []
    client = AcoustId("key", transport=mock.transport, limiter=RateLimiter(0))
    prints = SliceFingerprints(client, lambda: Path("/episode.opus"), lambda m, _: log.append(m))
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {}, prints)
    entry, track = _entry(artist, title, 239)
    entry.start_ms, entry.end_ms = 0, 239_000
    return finder.lookup(entry, track), prints, log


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
    the recordings (for a review)."""
    mock = MockAcoustId({GREEN_LIGHT_PRINT: "lookup_area_green_light"})
    found, _, _ = _fingerprinted(artist, title, mock, monkeypatch)
    assert (found.outcome, found.recording, found.release) == (
        MusicBrainzLookup.fingerprint_mismatch,
        None,
        None,
    )
    assert [(c.recording_mbid, c.reason, c.release_type) for c in found.candidates][:2] == [
        (
            uuid.UUID(AREA_GREEN_LIGHT_COMPILATION),
            MatchCandidateReason.fingerprint,
            "Album + Compilation",
        ),
        (uuid.UUID(AREA_GREEN_LIGHT), MatchCandidateReason.fingerprint, "Album"),
    ]
    assert found.candidates[0].found_by.endswith("score 0.93")
    assert found.candidates[0].reason_detail.startswith("the audio matches (AcoustID score 0.93)")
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
    entry, _ = _entry("Area", "Green Light", 239)
    entry.start_ms, entry.end_ms = 0, 239_000
    assert prints.lookup(entry) is None and len(mock.lookups) == asked
