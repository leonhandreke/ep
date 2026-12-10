"""Radio entries whose album is in the library (or the job) from another pressing
(``ep.importers.radio_albums``; docs/plans/radio-albums-other-pressing.md), with real
Popol Vuh responses (``tests.mock_musicbrainz``: "Popol Vuh entries on other
pressings")."""

import json
import uuid
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlmodel import Session, select

from ep.importers.albums import AlbumFinder, Lookup, edition_problem
from ep.importers.framework import Importer
from ep.importers.musicbrainz import import_release
from ep.importers.nts import NtsImporter
from ep.importers.proposal import IncomingRadioEpisodeTrack, IncomingTrack
from ep.importers.radio_albums import lookup_entry
from ep.models import (
    ImportKind,
    MusicBrainzLookup,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Track,
)
from ep.settings import Settings
from tests.fakes import FakeYtDlp, nts_transport
from tests.helpers import post
from tests.imports import _episode_data, _serve, episode_tracks, get_job, run_queued, start
from tests.mock_musicbrainz import (
    AH_JP,
    AH_US,
    AREA_GREEN_LIGHT,
    FRAGMENTS_OF_THE_MORNING,
    HOSIANNA_MANTRA,
    HOSIANNA_MANTRA_GROUP,
    HOSIANNA_MANTRA_JP,
    HOSIANNA_MANTRA_US,
    IM_GARTEN_DER_RUHE,
    NACHT_DER_SEELE_GROUP,
    TANTRIC_SONGS_1979,
    TANTRIC_SONGS_2012,
    WO_BIST_DU,
    WO_BIST_DU_GESEGNET,
    MockMusicBrainz,
)


class _Recording(MockMusicBrainz):
    """MusicBrainz whose lookup of a recording has these fields changed (``relations``
    ``[]``: no work)."""

    def __init__(self, mbid: str, **changes: Any) -> None:
        super().__init__()
        self.mbid, self.changes = mbid, changes

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        response = super()._handle(request)
        if request.url.path == f"/ws/2/recording/{self.mbid}":
            return httpx2.Response(
                200, content=json.dumps(json.loads(response.content) | self.changes)
            )
        return response


class _NoReleases(MockMusicBrainz):
    """MusicBrainz that knows no release of any recording."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/2/release" and "recording" in request.url.params:
            return httpx2.Response(200, content=b'{"releases": []}')
        return super()._handle(request)


def _lookup(finder: AlbumFinder, artist: str, title: str, mbid: str) -> Lookup:
    entry = IncomingRadioEpisodeTrack(
        position=1, track_key="e", artist_text=artist, title_text=title
    )
    track = IncomingTrack(key="e", medium_key=None, position=1, title=title, credit=[])
    return lookup_entry(finder, entry, track, uuid.UUID(mbid))


def _tantric_songs_finder(musicbrainz: MockMusicBrainz) -> AlbumFinder:
    """The library has "Die Nacht der Seele: Tantric Songs" from the 1979 release."""
    library = {uuid.UUID(NACHT_DER_SEELE_GROUP): uuid.UUID(TANTRIC_SONGS_1979)}
    return AlbumFinder(musicbrainz, musicbrainz.get_release, library)


WO_BIST_DU_TEXT = ("Popol Vuh", "Wo Bist Du, Der Du Überwunden Hast?")


def test_same_work_on_the_library_release() -> None:
    """The entry's recording (of a digital release) is on the album the library has from
    the 1979 release only as another recording, of the same work: it is that track."""
    found = _lookup(_tantric_songs_finder(MockMusicBrainz()), *WO_BIST_DU_TEXT, WO_BIST_DU)
    assert found.outcome is MusicBrainzLookup.same_song
    assert found.release is not None and found.release.id == uuid.UUID(TANTRIC_SONGS_1979)
    assert found.recording is not None and found.recording.id == uuid.UUID(WO_BIST_DU_GESEGNET)
    assert found.found_as is not None and found.found_as.id == uuid.UUID(WO_BIST_DU)
    assert "the same song as its track A4 " in found.detail
    assert "(a recording of the same work)" in found.detail


def test_medley_of_the_same_length() -> None:
    """Without the work: "Wo bist du…" is the first part of the medley "Wo bist Du… /
    Gesegnet Du…" (342.8 s; the entry's recording 341 s): the same song."""
    musicbrainz = _Recording(WO_BIST_DU, relations=[])
    found = _lookup(_tantric_songs_finder(musicbrainz), *WO_BIST_DU_TEXT, WO_BIST_DU)
    assert found.outcome is MusicBrainzLookup.same_song
    assert found.recording is not None and found.recording.id == uuid.UUID(WO_BIST_DU_GESEGNET)
    assert "(the first part of a medley, the same length)" in found.detail


def test_medley_of_another_length_gives_up() -> None:
    """A medley's first part of another length may be the song, not surely: nothing is
    taken, the detail says why."""
    musicbrainz = _Recording(WO_BIST_DU, relations=[], length=300_000)
    found = _lookup(_tantric_songs_finder(musicbrainz), *WO_BIST_DU_TEXT, WO_BIST_DU)
    assert found.outcome is MusicBrainzLookup.no_album
    assert found.recording is None and found.release is None
    assert "its track may be the same song, not surely" in found.detail
    assert "the first part of a medley, 5:00 and 5:45 long" in found.detail


def test_same_title_and_length_on_the_job_album() -> None:
    """The US "Ah!" after "Hosianna - Mantra" found the JP CD: the JP CD's "Ah!" (286 s,
    the US one 283 s), an album to add."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    first = _lookup(finder, "Popol Vuh", "Hosianna - Mantra", HOSIANNA_MANTRA)
    assert first.release is not None and first.release.id == uuid.UUID(HOSIANNA_MANTRA_JP)
    found = _lookup(finder, "Popol Vuh", "Ah!", AH_US)
    assert found.outcome is MusicBrainzLookup.album
    assert found.release is not None and found.release.id == uuid.UUID(HOSIANNA_MANTRA_JP)
    assert found.recording is not None and found.recording.id == uuid.UUID(AH_JP)
    assert "(the same title and length)" in found.detail


KYRIE_US = "6fb5cd8f-b645-44a1-9231-526ab969750f"


class _KyrieUS(MockMusicBrainz):
    """MusicBrainz that also knows the US LP's "Kyrie" (5:20): its lookup and its
    releases, the US LP only (made from the US "Ah!"'s, the US LP's track)."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        path, params = request.url.path, request.url.params
        if path == f"/ws/2/recording/{KYRIE_US}":
            request = httpx2.Request("GET", str(request.url).replace(KYRIE_US, AH_US))
            ah = json.loads(super()._handle(request).content)
            kyrie = ah | {"id": KYRIE_US, "title": "Kyrie", "length": 320_000}
            return httpx2.Response(200, content=json.dumps(kyrie))
        if path == "/ws/2/release" and params.get("recording") == KYRIE_US:
            request = httpx2.Request("GET", str(request.url).replace(KYRIE_US, AH_US))
        return super()._handle(request)


def test_the_release_with_most_of_the_job_recordings() -> None:
    """ "Hosianna - Mantra" (only on the JP CD) first, then "Ah!" and "Kyrie" of the US
    LP: the first pass would take the JP CD for the first entry; ``prefer`` takes the US
    LP, which has two of the three recordings, and the first entry gets its track of the
    same song."""
    finder = AlbumFinder(_KyrieUS(), _KyrieUS().get_release, {})
    entries = [
        ("Popol Vuh", "Hosianna - Mantra", HOSIANNA_MANTRA),
        ("Popol Vuh", "Ah!", AH_US),
        ("Popol Vuh", "Kyrie", KYRIE_US),
    ]
    first = [_lookup(finder, *entry) for entry in entries]
    assert first[0].release is not None and first[0].release.id == uuid.UUID(HOSIANNA_MANTRA_JP)
    preferred = finder.prefer(first)
    assert preferred == {uuid.UUID(HOSIANNA_MANTRA_GROUP): uuid.UUID(HOSIANNA_MANTRA_US)}
    found = [_lookup(finder, *entry) for entry in entries]
    assert {f.release.id for f in found if f.release is not None} == {uuid.UUID(HOSIANNA_MANTRA_US)}
    assert [f.outcome for f in found] == [MusicBrainzLookup.album] * 3
    assert found[0].recording is not None and found[0].recording.id != uuid.UUID(HOSIANNA_MANTRA)
    assert "the same song as its track A3 'Hosianna Mantra'" in found[0].detail
    assert [f.recording.id for f in found[1:] if f.recording] == [
        uuid.UUID(AH_US),
        uuid.UUID(KYRIE_US),
    ]


def test_a_tie_keeps_the_first_pass_release() -> None:
    """One recording on each pressing: the first pass's choice (the first entry's) stays."""
    musicbrainz = MockMusicBrainz()
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, {})
    entries = [("Popol Vuh", "Hosianna - Mantra", HOSIANNA_MANTRA), ("Popol Vuh", "Ah!", AH_US)]
    preferred = finder.prefer([_lookup(finder, *entry) for entry in entries])
    assert preferred == {uuid.UUID(HOSIANNA_MANTRA_GROUP): uuid.UUID(HOSIANNA_MANTRA_JP)}


def _serve_entries(
    responses: dict[str, httpx2.Response],
    entries: dict[int, tuple[str, str, str | None]],
    **fields: Any,
) -> None:
    """The NTS fixture episode with these entries (position -> artist, title, MBID),
    and these fields for each."""
    data = _episode_data()
    results = data["embeds"]["tracklist"]["results"]
    for position, (artist, title, mbid) in entries.items():
        results[position - 1].update(
            artist=artist, title=title, musicbrainz_track_id=mbid, **fields
        )
        results[position - 1].pop("isrc_id", None)
    _serve(responses, data)


def _albums(session: Session, group: str) -> list[ReleaseGroup]:
    query = select(ReleaseGroup).where(ReleaseGroup.mbid == uuid.UUID(group))
    return list(session.exec(query).all())


def test_one_release_per_release_group_and_job(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """Two entries on two pressings of "Hosianna Mantra" (the JP CD and the US LP): the
    job adds one release group, from the release the first entry found, the second
    entry's recording its track of the same song; nothing is left out for a conflict."""
    _serve_entries(
        responses,
        {
            2: ("Popol Vuh", "Hosianna - Mantra", HOSIANNA_MANTRA),
            3: ("Popol Vuh", "Ah!", AH_US),
        },
    )
    job = start(client)
    run_nts()

    [album] = _albums(session, HOSIANNA_MANTRA_GROUP)
    assert album.release_mbid == uuid.UUID(HOSIANNA_MANTRA_JP)
    tracks = episode_tracks(session)
    on_album = {
        (track.position, track.recording_id)
        for track in session.exec(select(Track).where(Track.release_group_id == album.id))
    }
    assert {(3, tracks[2].recording_id), (1, tracks[3].recording_id)} <= on_album
    ah = session.get_one(Recording, tracks[3].recording_id)
    assert ah.mbid == uuid.UUID(AH_JP)
    assert tracks[3].musicbrainz_lookup is MusicBrainzLookup.album
    assert "the same song as its track 1 'Ah!'" in tracks[3].musicbrainz_lookup_detail
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert not [message for message in log if message.startswith("album ")]


def test_rerun_moves_the_entry_to_the_library_track(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """An entry imported before as a loose recording (with the MBID of a digital
    release's "Wo bist du…"), the album in the library from the 1979 release: imported
    again, the entry is the album's track of the same work, and the loose recording
    goes."""
    _serve_entries(responses, {2: (*WO_BIST_DU_TEXT, WO_BIST_DU)})
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, _NoReleases(), importers)
    loose = episode_tracks(session)[2].recording
    assert loose is not None and loose.mbid == uuid.UUID(WO_BIST_DU) and not loose.tracks
    musicbrainz = MockMusicBrainz()
    album = import_release(session, musicbrainz.get_release(uuid.UUID(TANTRIC_SONGS_1979)))
    session.commit()

    start(client)
    run_queued(session, job_queue, settings, musicbrainz, importers)
    session.expire_all()
    entry = episode_tracks(session)[2]
    [track] = entry.recording.tracks if entry.recording else []
    assert (track.release_group_id, track.position) == (album.id, 4)
    assert entry.recording is not None
    assert entry.recording.mbid == uuid.UUID(WO_BIST_DU_GESEGNET)
    assert entry.source is not None and entry.source.recording_id == entry.recording.id
    assert entry.musicbrainz_lookup is MusicBrainzLookup.same_song
    assert session.get(Recording, loose.id) is None
    assert (
        session.exec(
            select(RadioEpisodeTrack).where(RadioEpisodeTrack.recording_id == loose.id)
        ).first()
        is None
    )


def test_rerun_adds_the_album_with_the_same_song(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """Both Hosianna Mantra entries imported before as loose recordings, the US "Ah!"
    with its MBID: imported again, the album comes from the JP CD and the entry is its
    "Ah!", a recording of its own (the loose one has the US MBID, and goes)."""
    _serve_entries(
        responses,
        {
            2: ("Popol Vuh", "Hosianna - Mantra", HOSIANNA_MANTRA),
            3: ("Popol Vuh", "Ah!", AH_US),
        },
    )
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, _NoReleases(), importers)
    loose = episode_tracks(session)[3].recording
    assert loose is not None and loose.mbid == uuid.UUID(AH_US)

    start(client)
    run_queued(session, job_queue, settings, MockMusicBrainz(), importers)
    session.expire_all()
    [album] = _albums(session, HOSIANNA_MANTRA_GROUP)
    entry = episode_tracks(session)[3]
    assert entry.recording is not None and entry.recording.mbid == uuid.UUID(AH_JP)
    assert [(t.release_group_id, t.position) for t in entry.recording.tracks] == [(album.id, 1)]
    assert session.get(Recording, loose.id) is None


def _loose_then_album(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    responses: dict[str, httpx2.Response],
    files: bool,
) -> tuple[Recording, Recording, RadioEpisodeTrack]:
    """Area's "Green Light" imported as a loose recording without an MBID (MusicBrainz
    knew no releases: two recordings fit), in a playlist and linked from a note; then
    "Fragments of the Morning" added from MusicBrainz (its "Green Light" without audio);
    then the episode imported again, which finds that recording. ``files``: both
    recordings have a link source. Returns the loose recording, the album's, and the
    entry."""
    _serve_entries(responses, {2: ("Area", "Green Light", None)}, duration=239)
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, _NoReleases(), importers)
    loose = episode_tracks(session)[2].recording
    assert loose is not None and loose.mbid is None
    musicbrainz = MockMusicBrainz()
    import_release(session, musicbrainz.get_release(uuid.UUID(FRAGMENTS_OF_THE_MORNING)))
    album = session.exec(
        select(Recording).where(Recording.mbid == uuid.UUID(AREA_GREEN_LIGHT))
    ).one()
    session.commit()
    night = post(client, "/api/playlists", {"name": "Night"})
    post(client, f"/api/playlists/{night['id']}/items", {"recording_id": str(loose.id)})
    area = album.artist_credit.names[0].artist_id
    client.put(f"/api/notes/artist/{area}", json={"body": f"[[recording:{loose.id}|that one]]"})
    if files:
        for n, recording in enumerate((loose, album)):
            uri = f"https://www.youtube.com/watch?v={n}"
            post(
                client,
                "/api/sources",
                {"kind": "youtube", "uri": uri, "recording_id": str(recording.id)},
            )

    start(client)
    run_queued(session, job_queue, settings, musicbrainz, importers)
    session.expire_all()
    return loose, album, episode_tracks(session)[2]


def test_loose_duplicate_is_merged(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """The lookup finds an MBID the library has as another recording, on an album
    without audio: the entry's loose recording (no MBID) is merged into it: the entry,
    its slice, the playlist item and the link follow, and it is gone."""
    loose, album, entry = _loose_then_album(
        client, session, job_queue, settings, ytdlp, responses, files=False
    )
    assert entry.recording_id == album.id
    assert entry.source is not None and entry.source.recording_id == album.id
    assert session.get(Recording, loose.id) is None
    [night] = client.get("/api/playlists").json()
    items = client.get(f"/api/playlists/{night['id']}").json()["items"]
    assert [item["recording"]["id"] for item in items] == [str(album.id)]
    [backlink] = client.get(f"/api/backlinks/recording/{album.id}").json()
    assert backlink["source"]["id"] == str(album.artist_credit.names[0].artist_id)
    assert entry.musicbrainz_lookup is MusicBrainzLookup.album
    assert not entry.candidates


def test_duplicates_with_files_are_not_merged(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """Both recordings have audio of their own: not merged, nothing to review; the
    outcome says why."""
    loose, album, entry = _loose_then_album(
        client, session, job_queue, settings, ytdlp, responses, files=True
    )
    assert entry.recording_id == loose.id
    assert session.get(Recording, loose.id) is not None
    assert entry.musicbrainz_lookup is MusicBrainzLookup.no_album
    assert f"another recording ({album.id}), not merged: both have files" in (
        entry.musicbrainz_lookup_detail
    )
    assert not entry.candidates


GARTEN_TEXT = ("Popol Vuh", "Im Garten der Gemeinschaft")


def _tantric_songs_in_library(
    session: Session, client: TestClient, change: str | None
) -> ReleaseGroup:
    """The library album "Die Nacht der Seele: Tantric Songs" from the 1979 release, as
    MusicBrainz has it; ``change``: "files" (its first recording gets a link source) or
    "edited" (its last track removed by hand)."""
    musicbrainz = MockMusicBrainz()
    album = import_release(session, musicbrainz.get_release(uuid.UUID(TANTRIC_SONGS_1979)))
    session.commit()
    first = sorted(album.tracks, key=lambda t: t.position)
    if change == "files":
        uri = "https://www.youtube.com/watch?v=t"
        post(
            client,
            "/api/sources",
            {"kind": "youtube", "uri": uri, "recording_id": str(first[0].recording_id)},
        )
    elif change == "edited":
        session.delete(first[-1])
        session.commit()
    return album


def test_album_follows_a_superset_edition(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """The entry's recording is a bonus track of the 2012 reissue only, which has the
    1979 release's 11 recordings at their positions; the library album (no files)
    follows the reissue: 4 tracks added, the 11 unchanged, the entry track 15."""
    album = _tantric_songs_in_library(session, client, None)
    before = {(t.position, t.id, t.recording_id) for t in album.tracks}
    _serve_entries(responses, {2: (*GARTEN_TEXT, IM_GARTEN_DER_RUHE)})
    job = start(client)
    run_nts()
    session.expire_all()
    album = session.get_one(ReleaseGroup, album.id)
    assert album.release_mbid == uuid.UUID(TANTRIC_SONGS_2012)
    assert len(album.tracks) == 15
    assert before <= {(t.position, t.id, t.recording_id) for t in album.tracks}
    entry = episode_tracks(session)[2]
    assert entry.recording is not None
    assert [t.position for t in entry.recording.tracks] == [15]
    assert entry.musicbrainz_lookup is MusicBrainzLookup.album
    log = [e["message"] for e in get_job(client, job["id"])["log"]]
    assert any(
        m.startswith("album 'Die Nacht der Seele: Tantric Songs' now follows")
        and "4 track(s) added" in m
        for m in log
    )


@pytest.mark.parametrize("change", ["files", "edited"])
def test_album_with_files_or_edited_stays(
    change: str,
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """An album with files, or edited by hand, does not follow another edition by
    itself: the entry gets no album, the detail says why."""
    album = _tantric_songs_in_library(session, client, change)
    _serve_entries(responses, {2: (*GARTEN_TEXT, IM_GARTEN_DER_RUHE)})
    start(client)
    run_nts()
    session.expire_all()
    album = session.get_one(ReleaseGroup, album.id)
    assert album.release_mbid == uuid.UUID(TANTRIC_SONGS_1979)
    assert len(album.tracks) == (11 if change == "files" else 10)
    entry = episode_tracks(session)[2]
    assert entry.musicbrainz_lookup is MusicBrainzLookup.no_album
    why = "has files" if change == "files" else "edited"
    assert "which the album does not follow" in entry.musicbrainz_lookup_detail
    assert why in entry.musicbrainz_lookup_detail


def test_edition_lacking_tracks() -> None:
    """The 1979 release lacks the reissue's 4 bonus tracks: an album from the reissue
    cannot follow it."""
    musicbrainz = MockMusicBrainz()
    reissue = musicbrainz.get_release(uuid.UUID(TANTRIC_SONGS_2012))
    original = musicbrainz.get_release(uuid.UUID(TANTRIC_SONGS_1979))
    assert edition_problem(original, reissue) is None
    assert (
        edition_problem(reissue, original)
        == "it lacks 4 of the album's tracks (or has them elsewhere)"
    )
