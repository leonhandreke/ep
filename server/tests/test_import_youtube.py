"""YouTube import end to end: saved yt-dlp output, MusicBrainz from the mock, fake downloads."""

import json
import uuid
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlmodel import Session, select

from ep import fingerprint
from ep.importers.framework import Importer, JobContext, match_proposal
from ep.importers.musicbrainz import import_release
from ep.importers.youtube import (
    YouTubeImporter,
    clean_chapter_title,
    clean_title,
    split_artist_title,
)
from ep.jobs.queue import create_import
from ep.metadata.musicbrainz import MusicBrainz
from ep.metadata.ytdlp import VideoInfo
from ep.models import (
    Artist,
    ImportKind,
    JobState,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
    Track,
)
from ep.repositories import local_path
from ep.settings import Settings
from tests.fakes import (
    CHAPTERED_VIDEO,
    PLAYLIST,
    PLAYLIST_CANONICAL,
    SINGLE_VIDEO,
    UNRELEASED,
    FakeYtDlp,
    png_bytes,
    web_transport,
)
from tests.imports import count, get_job, review, run_queued
from tests.mock_acoustid import MockAcoustId, fake_fpcalc
from tests.mock_musicbrainz import (
    AH_JP,
    AH_US,
    AREA_GREEN_LIGHT,
    AREA_GREEN_LIGHT_COMPILATION,
    FIND_ME,
    FRAGMENTS_OF_THE_MORNING,
    HOSIANNA_MANTRA_JP,
    NEIGHBORHOODS_RELEASE,
    MockMusicBrainz,
    fixture,
)

MOVEMENT_1_SEARCH_HIT = "4ecdd69e-a8bb-4b01-b510-809a1c3abc71"  # 6:00, in the search fixture
NEIGHBORHOODS = [
    "Saturday Morning Doze",
    "At the Store",
    "August Haze",
    "The Secret Place",
    "After School",
    "Gloaming",
    "From the Bluff",
    "Night Games",
]


@pytest.fixture
def run_youtube(
    session: Session, job_queue: InMemoryConnector, settings: Settings, ytdlp: FakeYtDlp
) -> Any:
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, web_transport())
    }

    def run_youtube() -> dict[uuid.UUID, JobState | None]:
        return run_queued(session, job_queue, settings, importers=importers)

    return run_youtube


def post_video(client: TestClient, url: str) -> dict[str, Any]:
    response = client.post("/api/imports", json={"kind": "youtube", "input": url})
    assert response.status_code == 201, response.text
    return response.json()


def issues(client: TestClient, job: dict[str, Any]) -> list[dict[str, Any]]:
    return get_job(client, job["id"])["proposal"]["issues"]


# Titles


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("aedis - salt echoes [d2e006]", ("aedis", "salt echoes")),
        ("Ernest Hood - Neighborhoods (Full Album)", ("Ernest Hood", "Neighborhoods")),
        ("Tales Under The Oak - The Toad Folk II (full album) (fantasy synth / folk)",
         ("Tales Under The Oak", "The Toad Folk II")),
        ("Nina Simone - Sinnerman (Official Audio)", ("Nina Simone", "Sinnerman")),
        ("Daft Punk - One More Time [Official Music Video] HD", ("Daft Punk", "One More Time")),
        ("Burial \u2013 Archangel (Lyrics)", ("Burial", "Archangel")),
        ("Artist - Song | Official Visualizer", ("Artist", "Song")),
        ("Premiere: Artist - Track (Extended Mix) [4K]", ("Artist", "Track (Extended Mix)")),
        ('Björk "Hyperballad"', ("Björk", "Hyperballad")),
        ("Artist - Song (Live at Glastonbury)", ("Artist", "Song (Live at Glastonbury)")),
        ("Body Music", (None, "Body Music")),
        # One noise word after the only dash is the title.
        ("Madonna - Music", ("Madonna", "Music")),
        ("India.Arie - Video", ("India.Arie", "Video")),
        ("Artist - Song - Video", ("Artist", "Song")),
        ("Nightcall - Official Video", (None, "Nightcall")),
        ("Artist - Song - HD", ("Artist", "Song")),
        ("Saturday Morning Doze", (None, "Saturday Morning Doze")),
    ],
)  # fmt: skip
def test_video_titles(title: str, expected: tuple[str | None, str]) -> None:
    assert split_artist_title(clean_title(title)) == expected


def test_chapter_titles() -> None:
    assert clean_chapter_title("Track 01: Traces of Absence") == "Traces of Absence"
    assert clean_chapter_title("03 - Night Games") == "Night Games"
    assert clean_chapter_title("1. Intro (Official Audio)") == "Intro"
    assert clean_chapter_title("The Festival (Tale)") == "The Festival (Tale)"
    assert clean_chapter_title("2046") == "2046"


# A single video


def test_single_video_is_a_loose_recording(
    client: TestClient, session: Session, run_youtube: Any, settings: Settings, ytdlp: FakeYtDlp
) -> None:
    job = post_video(client, "https://youtu.be/GSWtPDAN3PE?si=tracking")
    assert job["input"] == SINGLE_VIDEO
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert "YouTube: 'salt echoes' by aedis (from 'aedis - salt echoes [d2e006]')" in log
    assert any("not found in MusicBrainz; importing it as entered" in m for m in log)
    assert any(m.startswith(f"downloading {SINGLE_VIDEO}: 50%") for m in log), log

    recording = session.exec(select(Recording)).one()
    assert (recording.title, recording.artist_credit.name) == ("salt echoes", "aedis")
    assert (recording.mbid, recording.length_ms, recording.tracks) == (None, 409000, [])
    assert count(session, ReleaseGroup) == 0
    # The summary: one loose track, and where to go to (the recording, its new artist).
    summary = get_job(client, job["id"])
    assert summary["created"]["loose_recordings"] == 1 and summary["created"]["tracks"] == 0
    artist = session.exec(select(Artist)).one()
    assert [(e["type"], e["id"], e["title"]) for e in summary["created_entities"]] == [
        ("recording", str(recording.id), "salt echoes"),
        ("artist", str(artist.id), "aedis"),
    ]
    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    assert file.recording_id == recording.id and file.managed and file.codec == "opus"
    assert (
        local_path(file.uri or "", settings) == settings.library_dir / "aedis" / "salt echoes.opus"
    )
    assert file.parent is not None
    assert (file.parent.kind, file.parent.uri) == (SourceKind.youtube, SINGLE_VIDEO)

    # Playable: the stream endpoint serves the file.
    response = client.get(f"/api/sources/{file.id}/stream")
    assert (
        response.status_code == 200
        and response.content == local_path(file.uri or "", settings).read_bytes()
    )

    # The same video again, by another URL: nothing new.
    post_video(client, "https://www.youtube.com/watch?v=GSWtPDAN3PE&feature=share")
    run_youtube()
    assert count(session, Source) == 2 and count(session, Recording) == 1
    assert ytdlp.downloads == [SINGLE_VIDEO]


def movement_video(
    ytdlp: FakeYtDlp,
    seconds: float | None,
    title: str = "Floating Points, Pharoah Sanders - Movement 1 [Official Audio]",
) -> str:
    url = "https://www.youtube.com/watch?v=bbbbbbbbbbb"
    ytdlp.videos[url] = VideoInfo(
        id="bbbbbbbbbbb",
        title=title,
        webpage_url=url,
        channel="Luaka Bop",
        duration=seconds,
    )
    return url


def test_single_video_identified_in_musicbrainz(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    """One search hit with the same title, artist (featured artists aside) and length:
    its recording, with MusicBrainz's credit."""
    post_video(client, movement_video(ytdlp, 360))
    run_youtube()
    recording = session.exec(select(Recording)).one()
    assert recording.mbid == uuid.UUID(MOVEMENT_1_SEARCH_HIT)
    assert recording.artist_credit.name == (
        "Floating Points, Pharoah Sanders feat. London Symphony Orchestra"
    )
    artists = session.exec(select(Artist)).all()
    assert len(artists) == 3 and all(artist.mbid for artist in artists)


def test_single_video_naming_one_of_the_artists(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    """A video naming only one of the recording's artists is found as radio entries are
    (``ep.importers.recordings``: any one artist of the credit fits): the only hit of
    the video's length; the others are longer or shorter."""
    job = post_video(client, movement_video(ytdlp, 360, "Pharoah Sanders - Movement 1"))
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    recording = session.exec(select(Recording)).one()
    assert recording.mbid == uuid.UUID(MOVEMENT_1_SEARCH_HIT)
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert (
        "found in MusicBrainz (search by title and artist): recording 'Movement 1' "
        f"({MOVEMENT_1_SEARCH_HIT})"
    ) in log


def test_single_video_uncertain_in_musicbrainz(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    """Without a length the hit is not certain: the inbox asks."""
    job = post_video(client, movement_video(ytdlp, None))
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    [issue] = issues(client, job)
    assert issue["kind"] == "uncertain_metadata"
    assert issue["choices"] == ["pick_candidate", "keep_as_entered", "skip"]
    [candidate] = issue["candidates"]
    assert (candidate["type"], candidate["id"]) == ("musicbrainz_recording", MOVEMENT_1_SEARCH_HIT)

    review(client, job["id"], {"issue_id": issue["id"], "choice": "keep_as_entered"})
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    recording = session.exec(select(Recording)).one()
    assert (recording.title, recording.mbid) == ("Movement 1", None)


def video(ytdlp: FakeYtDlp, title: str, seconds: float) -> str:
    url = "https://www.youtube.com/watch?v=ccccccccccc"
    ytdlp.videos[url] = VideoInfo(
        id="ccccccccccc", title=title, webpage_url=url, channel="Some Channel", duration=seconds
    )
    return url


def test_single_video_of_another_length_is_asked_about(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    """MusicBrainz's only recording of Paul Haig's "Find Me" is 5:32 long, the video
    4:00 (a video edit, say): not taken, not dropped either. The inbox asks; picked, the
    video is that recording, a track of its album."""
    job = post_video(client, video(ytdlp, "Paul Haig - Find Me", 240))
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    [issue] = issues(client, job)
    assert issue["kind"] == "uncertain_metadata"
    assert issue["message"] == (
        "MusicBrainz's only recording like 'Find Me' by Paul Haig is 5:32 long, the video "
        "4:00. Use it, "
        "or import the video as entered."
    )
    assert [c["id"] for c in issue["candidates"]] == [FIND_ME]

    choice = {"issue_id": issue["id"], "choice": "pick_candidate", "candidate_id": FIND_ME}
    review(client, job["id"], choice)
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    recording = session.get_one(Recording, file.recording_id)
    assert recording.mbid == uuid.UUID(FIND_ME)
    assert [t.release_group.title for t in recording.tracks] == ["Cinematique 3"]


def test_single_video_picked_is_a_track_of_its_album(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    """Area's "Green Light" has two recordings as long as the video: the studio one is
    offered first. Picked, the video is its track on the album "Fragments of the
    Morning", which the import adds with all its tracks (``AlbumFinder.album_of``)."""
    job = post_video(client, video(ytdlp, "Area - Green Light", 226))
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    [issue] = issues(client, job)
    assert [c["id"] for c in issue["candidates"]] == [
        AREA_GREEN_LIGHT,
        AREA_GREEN_LIGHT_COMPILATION,
    ]
    choice = {"issue_id": issue["id"], "choice": "pick_candidate", "candidate_id": AREA_GREEN_LIGHT}
    review(client, job["id"], choice)
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}

    album = session.exec(select(ReleaseGroup)).one()
    assert album.release_mbid == uuid.UUID(FRAGMENTS_OF_THE_MORNING)
    assert len(album.tracks) > 1
    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    [track] = [t for t in album.tracks if t.recording_id == file.recording_id]
    assert track.recording.mbid == uuid.UUID(AREA_GREEN_LIGHT)
    read = get_job(client, job["id"])
    log = [entry["message"] for entry in read["log"]]
    assert any(m.startswith("album from MusicBrainz: picked: Green Light") for m in log), log
    # The album to go to, then its artists; its recordings are all on its tracks.
    assert read["created"]["loose_recordings"] == 0
    entities = [(e["type"], e["title"]) for e in read["created_entities"]]
    assert entities[0] == ("release_group", album.title)
    assert {type for type, _ in entities[1:]} == {"artist"}

    # A deleted entity is left out.
    session.delete(album)
    session.commit()
    entities = [e["type"] for e in get_job(client, job["id"])["created_entities"]]
    assert "release_group" not in entities


def test_album_without_a_cover_art_archive_cover_takes_the_video_thumbnail(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
) -> None:
    """Neither the release nor its release group has a Cover Art Archive cover: the
    album's cover is the thumbnail yt-dlp embedded in the downloaded video."""
    caa: list[str] = []

    def no_caa(request: httpx2.Request) -> httpx2.Response:
        if request.url.host.endswith("coverartarchive.org"):
            caa.append(str(request.url))
            return httpx2.Response(404, content=b"not found")
        return web_transport().handle_request(request)

    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, httpx2.MockTransport(no_caa))
    }
    job = post_video(client, video(ytdlp, "Area - Green Light", 226))
    run_queued(session, job_queue, settings, importers=importers)
    [issue] = issues(client, job)
    choice = {"issue_id": issue["id"], "choice": "pick_candidate", "candidate_id": AREA_GREEN_LIGHT}
    review(client, job["id"], choice)
    states = run_queued(session, job_queue, settings, importers=importers)
    assert states == {uuid.UUID(job["id"]): JobState.done}

    album = session.exec(select(ReleaseGroup)).one()
    assert len(caa) == 2  # the release's cover, then its release group's
    assert album.cover_uri is not None
    assert local_path(album.cover_uri, settings).read_bytes() == png_bytes()
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert "cover not fetched: trying the picture embedded in the downloaded file" in log, log


def test_single_video_found_by_fingerprint(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With an AcoustID key, a video the text lookup is not sure of (two recordings of
    "Green Light" as long as it) is downloaded and fingerprinted: AcoustID matches both
    (the compilation's reuses the album's audio); the one on a studio album ranks above
    the other, so it is the video's, and the video its track on that album."""
    monkeypatch.setattr(fingerprint, "run_pipeline", fake_fpcalc)
    settings.acoustid_api_key = "test-key"
    mock = MockAcoustId({"FP@0.000+120.000": "lookup_area_green_light"}, web_transport())
    url = video(ytdlp, "Area - Green Light", 226)
    job = post_video(client, url)
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, mock.transport)
    }
    states = run_queued(session, job_queue, settings, importers=importers)
    assert states == {uuid.UUID(job["id"]): JobState.done}
    assert ytdlp.downloads == [url] and len(mock.lookups) == 1
    album = session.exec(select(ReleaseGroup)).one()
    assert album.release_mbid == uuid.UUID(FRAGMENTS_OF_THE_MORNING)
    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    assert session.get_one(Recording, file.recording_id).mbid == uuid.UUID(AREA_GREEN_LIGHT)
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert (
        "found in MusicBrainz (by fingerprint at 0:00-2:00, score 0.87): recording "
        f"'Green Light' ({AREA_GREEN_LIGHT})"
    ) in log


class _AhSearch(MockMusicBrainz):
    """MusicBrainz whose recording search for Popol Vuh's "Ah!" finds the US LP's
    recording (its lookup, with the releases it is on)."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/2/recording" and "Ah!" in request.url.params["query"]:
            self.requests.append(request)
            hit = json.loads(fixture("recording_ah_us")) | {"score": 100}
            hit["releases"] = json.loads(fixture("browse_releases_ah_us"))["releases"]
            return httpx2.Response(200, content=json.dumps({"recordings": [hit]}))
        return super()._handle(request)


def test_single_video_of_the_same_song_on_a_library_album(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
) -> None:
    """The video is the US LP's "Ah!"; the library has "Hosianna Mantra" from the JP CD,
    whose "Ah!" is the same song (same title and length): the video plays that
    recording, no other pressing is added."""
    album = import_release(session, MockMusicBrainz().get_release(uuid.UUID(HOSIANNA_MANTRA_JP)))
    session.commit()
    job = post_video(client, video(ytdlp, "Popol Vuh - Ah!", 283))
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, web_transport())
    }
    states = run_queued(session, job_queue, settings, _AhSearch(), importers)
    assert states == {uuid.UUID(job["id"]): JobState.done}
    assert count(session, ReleaseGroup) == 1
    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    recording = session.get_one(Recording, file.recording_id)
    assert recording.mbid == uuid.UUID(AH_JP)
    assert [t.release_group_id for t in recording.tracks] == [album.id]
    assert session.exec(select(Recording).where(Recording.mbid == uuid.UUID(AH_US))).first() is None
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert any(m.startswith("on a library album:") for m in log), log


def test_unavailable_video_is_an_issue(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    ytdlp.unavailable.add(SINGLE_VIDEO)
    job = post_video(client, SINGLE_VIDEO)
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    [issue] = issues(client, job)
    assert issue["kind"] == "metadata_not_found"
    assert "This video has been removed" in issue["message"]
    assert issue["choices"] == ["retry", "skip"]

    # Retry once it is back.
    ytdlp.unavailable.clear()
    review(client, job["id"], {"issue_id": issue["id"], "choice": "retry"})
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    assert count(session, Recording) == 1


# A video with chapters


def test_chaptered_video_is_a_single_file_album(
    client: TestClient, session: Session, run_youtube: Any, settings: Settings
) -> None:
    job = post_video(client, CHAPTERED_VIDEO)
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    release_group = session.exec(select(ReleaseGroup)).one()
    assert (release_group.title, release_group.artist_credit.name) == (
        "The Toad Folk II",
        "Tales Under The Oak",
    )
    assert release_group.cover_uri is not None
    tracks = sorted(release_group.tracks, key=lambda t: t.position)
    assert len(tracks) == 9
    assert tracks[0].recording.title == "Wild Swamps"
    assert tracks[8].recording.title == "The Festival (Tale)"
    assert tracks[1].recording.length_ms == 195000

    file = session.exec(select(Source).where(Source.kind == SourceKind.file)).one()
    assert file.recording_id is None  # a container
    assert local_path(file.uri or "", settings).relative_to(settings.library_dir).as_posix() == (
        "Tales Under The Oak/The Toad Folk II/The Toad Folk II.opus"
    )
    slices = sorted(file.children, key=lambda s: s.start_ms or 0)
    assert [(s.start_ms, s.end_ms) for s in slices[:2]] == [(0, 315000), (315000, 510000)]
    assert slices[-1].end_ms == 3977000
    response = client.get(f"/api/tracks/{tracks[1].id}")
    playability = response.json()["playability"]
    assert (playability["state"], playability["playback"]["start_ms"]) == ("slice", 315000)


# A playlist


def test_playlist_is_one_release_group(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    job = post_video(client, PLAYLIST)
    assert job["input"] == PLAYLIST_CANONICAL
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    # Entry 3, "Unreleased" (another channel), is not on the release MusicBrainz has.
    [issue] = issues(client, job)
    assert issue["kind"] == "uncertain_metadata"
    assert issue["subject"]["key"] == UNRELEASED
    assert issue["choices"] == ["keep_as_entered", "skip"]
    assert ytdlp.downloads == []

    review(client, job["id"], {"issue_id": issue["id"], "choice": "keep_as_entered"})
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    release_group = session.exec(select(ReleaseGroup)).one()
    assert release_group.title == "Neighborhoods"
    assert release_group.release_mbid == uuid.UUID(NEIGHBORHOODS_RELEASE)
    assert release_group.artist_credit.name == "Ernest Hood"
    tracks = sorted(release_group.tracks, key=lambda t: t.position)
    assert [t.recording.title for t in tracks] == NEIGHBORHOODS
    assert all(t.recording.mbid for t in tracks)
    files = session.exec(select(Source).where(Source.kind == SourceKind.file)).all()
    assert len(files) == 9 and len(ytdlp.downloads) == 9
    assert {f.recording_id for f in files} >= {t.recording_id for t in tracks}
    # A recording without release group; without artist fields or "Artist - Title",
    # a playlist entry is credited to the playlist's artist.
    unreleased = session.exec(select(Recording).where(Recording.title == "Unreleased")).one()
    assert (unreleased.artist_credit.name, unreleased.tracks) == ("Ernest Hood", [])


def test_failed_playlist_entries_do_not_lose_the_rest(
    client: TestClient, session: Session, run_youtube: Any, ytdlp: FakeYtDlp
) -> None:
    removed = "https://www.youtube.com/watch?v=YwNUiTGxqG4"  # 2. At the Store
    blocked = "https://www.youtube.com/watch?v=01rc740rdNY"  # 9. Night Games
    ytdlp.unavailable.add(removed)
    ytdlp.failing_downloads.add(blocked)
    job = post_video(client, PLAYLIST)
    run_youtube()
    unreleased = next(i for i in issues(client, job) if i["subject"]["key"] == UNRELEASED)
    review(client, job["id"], {"issue_id": unreleased["id"], "choice": "skip"})
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    [gone] = [i for i in issues(client, job) if i["answer"] is None]
    assert (gone["kind"], gone["subject"]["key"]) == ("metadata_not_found", removed)
    assert "This video has been removed" in gone["message"]
    assert ytdlp.downloads == []  # nothing is downloaded while metadata is open

    # Skipped: the others are downloaded and imported; one of them fails.
    review(client, job["id"], {"issue_id": gone["id"], "choice": "skip"})
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.needs_review}
    [failed] = [i for i in issues(client, job) if i["answer"] is None]
    assert (failed["kind"], failed["subject"]["key"]) == ("download_failed", blocked)
    assert "available in your country" in failed["message"]
    assert failed["blocking"] is False
    assert len(session.exec(select(Source).where(Source.kind == SourceKind.file)).all()) == 6

    review(client, job["id"], {"issue_id": failed["id"], "choice": "skip"})
    assert run_youtube() == {uuid.UUID(job["id"]): JobState.done}
    files = session.exec(select(Source).where(Source.kind == SourceKind.file)).all()
    assert len(files) == 6
    # The entries downloaded before the failure were not downloaded again.
    assert len(ytdlp.downloads) == 7
    release_group = session.exec(select(ReleaseGroup)).one()
    with_files = {f.recording_id for f in files}
    played = [t.recording.title for t in release_group.tracks if t.recording_id in with_files]
    assert sorted(played) == sorted(set(NEIGHBORHOODS) - {"At the Store", "Night Games"})
    assert count(session, Track) == 8  # the release's tracks, as MusicBrainz lists them


# The real fixture URLs (metadata only)


@pytest.mark.network
@pytest.mark.parametrize("url", [SINGLE_VIDEO, PLAYLIST_CANONICAL])
def test_network_metadata(session: Session, settings: Settings, url: str) -> None:
    job = create_import(session, ImportKind.youtube, url)
    with MusicBrainz() as musicbrainz:
        ctx = JobContext(session, job, musicbrainz, settings)
        proposal = YouTubeImporter().build(ctx)
        match_proposal(ctx, proposal)
    if url == SINGLE_VIDEO:
        [track] = proposal.loose_tracks
        assert (track.title, track.credit[0].credited_name) == ("salt echoes", "aedis")
    else:
        [release] = proposal.releases
        assert release.title == "Neighborhoods"
        assert release.release_mbid is not None
        assert len(release.tracks) == 8
        assert [t.key for t in proposal.loose_tracks] == [UNRELEASED]


NOT_MOVING_FACE_VALUE = "99dce3cd-d1bd-4be1-ac50-bfdb27f3d394"


class _NotMovingSearch(MockMusicBrainz):
    """MusicBrainz whose recording search for the song "I'm Not Moving" by Phil Collins
    finds Face Value's recording (2:35); nothing for "Phil Collins" by "I'm Not Moving"."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        query = request.url.params.get("query", "")
        if (
            request.url.path == "/ws/2/recording"
            and 'recording:"I\'m Not Moving"' in query
            and 'artist:"Phil Collins"' in query
        ):
            self.requests.append(request)
            artist = {
                "id": "401c3991-b76b-499d-8082-9f2df958ef78",
                "name": "Phil Collins",
                "sort-name": "Collins, Phil",
            }
            hit = {
                "id": NOT_MOVING_FACE_VALUE,
                "title": "I\u2019m Not Moving",
                "length": 155373,
                "score": 100,
                "artist-credit": [{"name": "Phil Collins", "joinphrase": "", "artist": artist}],
            }
            return httpx2.Response(200, content=json.dumps({"recordings": [hit]}))
        return super()._handle(request)


def test_single_video_titled_title_then_artist(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
) -> None:
    """ "I'm Not Moving (Idjut Boys Edit) - Phil Collins" is title - artist: MusicBrainz
    has the song "I'm Not Moving" by Phil Collins, and no song "Phil Collins". The edit
    (4:42) is no recording MusicBrainz has (the original is 2:35): imported as entered,
    the right way round."""
    job = post_video(client, video(ytdlp, "I'm Not Moving (Idjut Boys Edit) - Phil Collins", 282))
    importers: dict[ImportKind, Importer] = {
        ImportKind.youtube: YouTubeImporter(ytdlp, web_transport())
    }
    states = run_queued(session, job_queue, settings, _NotMovingSearch(), importers)
    assert states == {uuid.UUID(job["id"]): JobState.done}, issues(client, job)
    recording = session.exec(select(Recording)).one()
    assert (recording.title, recording.artist_credit.name, recording.mbid) == (
        "I'm Not Moving (Idjut Boys Edit)",
        "Phil Collins",
        None,
    )
    assert [a.name for a in session.exec(select(Artist))] == ["Phil Collins"]
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert (
        "'I'm Not Moving (Idjut Boys Edit) - Phil Collins' is title - artist: MusicBrainz "
        "has the song by Phil Collins"
    ) in log, log
    assert (
        "'I'm Not Moving (Idjut Boys Edit) — Phil Collins' not found in MusicBrainz; "
        "importing it as entered" in log
    ), log
