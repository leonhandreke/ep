"""Sharing (``ep.api.share``): the public share API, open with auth on, the share links,
the ZIP download and the share page."""

import io
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from ep.main import app
from ep.settings import Settings, get_settings
from tests.helpers import make_recording, make_track, post, radio_episode

PNG = (Path(__file__).parent / "fixtures" / "cover.png").read_bytes()
AUTH = ("leon", "pw")


@pytest.fixture
def public(client: TestClient, settings: Settings, tmp_path: Path) -> Iterator[TestClient]:
    """Auth on, a public URL, and a share page of two files."""
    page = tmp_path / "share"
    (page / "_next" / "static").mkdir(parents=True)
    (page / "index.html").write_text("<html>share</html>")
    (page / "_next" / "static" / "app.js").write_text("js")
    changed = settings.model_copy(
        update={
            "auth_username": AUTH[0],
            "auth_password": AUTH[1],
            "public_url": "https://ep.example.org",
            "share_dir": page,
        }
    )
    app.dependency_overrides[get_settings] = lambda: changed
    yield client


def _album(client: TestClient, library: dict[str, Any]) -> dict[str, Any]:
    """The Cocteau Twins album: Evangeline (a file), a track with no file, and a third
    that plays the first second of Evangeline's file (a slice)."""
    [album] = client.get(f"/api/artists/{library['cocteau']['id']}/release-groups").json()
    silent = make_recording(client, library["cocteau"], "Silent")
    make_track(client, album, silent, 2)
    cut = make_recording(client, library["cocteau"], "Intro")
    make_track(client, album, cut, 3)
    post(
        client,
        "/api/sources",
        {
            "kind": "slice",
            "parent_id": library["album_file"]["id"],
            "start_ms": 0,
            "end_ms": 1000,
            "recording_id": cut["id"],
        },
    )
    return album


def test_share_an_album(client: TestClient, library: dict[str, Any], audio_dir: Path) -> None:
    album = _album(client, library)
    client.put(
        f"/api/covers/release-group/{album['id']}",
        content=PNG,
        headers={"Content-Type": "image/png"},
    )
    share = client.get(f"/api/share/album/{album['id']}").json()
    base = f"/api/share/album/{album['id']}"
    assert (share["kind"], share["title"], share["artist"]) == (
        "album",
        "Four-Calendar Café",
        "Cocteau Twins",
    )
    assert share["cover_url"].startswith(f"{base}/cover?v=")
    assert share["download_url"] == f"{base}/download"
    tracks = share["tracks"]
    assert [(t["number"], t["title"]) for t in tracks] == [
        ("1", "Evangeline"),
        ("2", "Silent"),
        ("3", "Intro"),
    ]
    assert tracks[0]["stream_url"] == f"{base}/tracks/0/audio"
    assert tracks[1]["stream_url"] is None and tracks[1]["download_url"] is None

    # A whole file with Range; a slice cut out (Ogg FLAC).
    flac = (audio_dir / "album.flac").read_bytes()
    assert client.get(tracks[0]["stream_url"]).content == flac
    ranged = client.get(tracks[0]["stream_url"], headers={"Range": "bytes=0-3"})
    assert (ranged.status_code, ranged.content) == (206, b"fLaC")
    cut = client.get(tracks[2]["stream_url"])
    assert cut.headers["content-type"] == "audio/ogg" and cut.content.startswith(b"OggS")
    download = client.get(tracks[0]["download_url"])
    assert "Evangeline.flac" in download.headers["content-disposition"]
    assert client.get(f"{base}/tracks/1/audio").status_code == 404
    assert client.get(f"{base}/tracks/9/audio").status_code == 404

    # The ZIP: a folder, the tracks that play.
    response = client.get(share["download_url"])
    assert response.headers["content-type"] == "application/zip"
    assert "Cocteau Twins - Four-Calendar Caf" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == [
            "Cocteau Twins - Four-Calendar Café/01 Evangeline.flac",
            "Cocteau Twins - Four-Calendar Café/03 Intro.oga",
        ]
        assert archive.read(archive.namelist()[0]) == flac
        assert archive.read(archive.namelist()[1]).startswith(b"OggS")

    assert client.get(share["cover_url"]).content == PNG
    assert client.get(f"/api/share/album/{uuid.uuid4()}").status_code == 404
    assert client.get(f"/api/share/artist/{album['id']}").status_code == 422


def test_share_a_track_and_a_playlist(client: TestClient, library: dict[str, Any]) -> None:
    ruth = library["ruth"]
    share = client.get(f"/api/share/track/{ruth['id']}").json()
    assert (share["title"], share["artist"]) == ("Ruth Marie", "Mark Kozelek")
    [track] = share["tracks"]
    assert track["album"] is None
    # A loose recording: the picture in its file.
    assert track["cover_url"] == f"/api/share/track/{ruth['id']}/tracks/0/cover"
    assert client.get(track["cover_url"]).headers["content-type"] == "image/png"
    download = client.get(share["download_url"])
    assert download.headers["content-type"] == "audio/mpeg"
    assert 'filename="Mark Kozelek - Ruth Marie.mp3"' in download.headers["content-disposition"]

    playlist = post(client, "/api/playlists", {"name": "Late"})
    for recording in (library["evangeline"], ruth, library["limbos"][0]):
        post(client, f"/api/playlists/{playlist['id']}/items", {"recording_id": recording["id"]})
    share = client.get(f"/api/share/playlist/{playlist['id']}").json()
    assert (share["title"], share["artist"], share["cover_url"]) == ("Late", None, None)
    assert [(t["number"], t["artist"], t["album"]) for t in share["tracks"]] == [
        ("1", "Cocteau Twins", "Four-Calendar Café"),
        ("2", "Mark Kozelek", None),
        ("3", "YMO", None),
    ]
    response = client.get(share["download_url"])
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == [
            "Late/01 Cocteau Twins - Evangeline.flac",
            "Late/02 Mark Kozelek - Ruth Marie.mp3",
        ]


def test_shares_are_public_and_not_indexed(library: dict[str, Any], public: TestClient) -> None:
    ruth = library["ruth"]["id"]
    share = public.get(f"/api/share/track/{ruth}")
    assert share.status_code == 200
    assert share.headers["x-robots-tag"] == "noindex, nofollow"
    assert public.get(share.json()["tracks"][0]["stream_url"]).status_code == 200
    # The rest of the API is not.
    assert public.get(f"/api/recordings/{ruth}").status_code == 401
    assert public.get(f"/api/sources/{library['album_file']['id']}/stream").status_code == 401

    # The link: from the API, with auth.
    assert public.get(f"/api/share-links/track/{ruth}").status_code == 401
    assert public.get("/api/server", auth=AUTH).json()["sharing"] is True
    link = public.get(f"/api/share-links/track/{ruth}", auth=AUTH).json()
    assert link == {"url": f"https://ep.example.org/share/track/{ruth}"}
    missing = public.get(f"/api/share-links/playlist/{ruth}", auth=AUTH)
    assert missing.status_code == 404

    # The page: its files, its index.html for any other path under /share.
    page = public.get(f"/share/track/{ruth}")
    assert (page.status_code, page.text) == (200, "<html>share</html>")
    assert page.headers["x-robots-tag"] == "noindex, nofollow"
    assert public.get("/share").text == "<html>share</html>"
    asset = public.get("/share/_next/static/app.js")
    assert asset.text == "js" and "immutable" in asset.headers["cache-control"]
    assert public.get("/share/..%2F..%2Fetc%2Fpasswd").text == "<html>share</html>"


def test_no_share_links_without_a_public_url(client: TestClient, library: dict[str, Any]) -> None:
    assert client.get("/api/server").json()["sharing"] is False
    response = client.get(f"/api/share-links/track/{library['ruth']['id']}")
    assert response.status_code == 409
    assert "EP_PUBLIC_URL" in response.json()["detail"]


def test_radio_excerpts_play(client: TestClient, session: Session, library: dict[str, Any]) -> None:
    """A recording heard only on the radio plays its excerpt; a playlist's radio entries
    (matched or not) play their slices."""
    heard = make_recording(client, library["cocteau"], "Heard Once")
    [matched, unmatched] = radio_episode(
        session,
        library["album_file"]["uri"],
        [
            ("Cocteau Twins", "Heard Once", uuid.UUID(heard["id"]), 0, 1000),
            ("Somebody", "Untitled", None, 1000, 2000),
        ],
    )
    share = client.get(f"/api/share/track/{heard['id']}").json()
    [track] = share["tracks"]
    assert track["stream_url"] is not None
    cut = client.get(track["stream_url"])
    assert cut.status_code == 200 and cut.content.startswith(b"OggS")

    playlist = post(client, "/api/playlists", {"name": "Radio"})
    for entry in (matched, unmatched):
        post(client, f"/api/playlists/{playlist['id']}/items", {"episode_track_id": str(entry.id)})
    share = client.get(f"/api/share/playlist/{playlist['id']}").json()
    assert [t["album"] for t in share["tracks"]] == ["Episode night", "Episode night"]
    for track in share["tracks"]:
        cut = client.get(track["stream_url"])
        assert cut.status_code == 200 and cut.content.startswith(b"OggS")
