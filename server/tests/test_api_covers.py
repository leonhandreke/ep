import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlmodel import Session

from ep.models import Source
from tests.helpers import (
    make_artist,
    make_recording,
    make_release_group,
    make_source,
    make_track,
    post,
)

PNG = (Path(__file__).parent / "fixtures" / "cover.png").read_bytes()
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 16


def _ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def test_upload_get_replace_and_delete_cover(client: TestClient, library_dir: Path) -> None:
    release_group = make_release_group(client, make_artist(client))
    id = release_group["id"]
    url = f"/api/covers/release-group/{id}"
    assert release_group["cover_url"] is None
    assert "cover_uri" not in release_group
    assert client.get(url).status_code == 404

    response = client.put(url, content=PNG, headers={"Content-Type": "image/png"})
    assert response.status_code == 200
    cover_url = response.json()["cover_url"]
    assert cover_url.startswith(f"{url}?v=")
    assert client.get(f"/api/release-groups/{id}").json()["cover_url"] == cover_url
    [stored] = (library_dir / "_covers" / "release-group").iterdir()
    assert stored.read_bytes() == PNG

    # The versioned URL may be cached for good; the bare one is revalidated by ETag.
    response = client.get(cover_url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG
    assert "immutable" in response.headers["cache-control"]
    etag = response.headers["etag"]
    assert client.get(url).headers["cache-control"] == "no-cache"
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304

    # Replacing the image changes the URL and the ETag, and removes the old file.
    assert client.put(url, content=JPEG, headers={"Content-Type": "image/jpeg"}).status_code == 200
    replaced = client.get(f"/api/release-groups/{id}").json()["cover_url"]
    assert replaced != cover_url
    assert not stored.exists()
    response = client.get(url, headers={"If-None-Match": etag})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert client.get(cover_url).headers["cache-control"] == "no-cache"  # an old version

    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404
    assert client.get(f"/api/release-groups/{id}").json()["cover_url"] is None
    assert list((library_dir / "_covers" / "release-group").iterdir()) == []


def test_cover_upload_must_be_an_image(client: TestClient) -> None:
    release_group = make_release_group(client, make_artist(client))
    url = f"/api/covers/release-group/{release_group['id']}"
    response = client.put(url, content=b"not an image", headers={"Content-Type": "image/png"})
    assert response.status_code == 415
    assert (
        client.put(
            f"/api/covers/release-group/{uuid.uuid4()}",
            content=PNG,
            headers={"Content-Type": "image/png"},
        ).status_code
        == 404
    )


def test_deleting_release_group_deletes_its_cover(client: TestClient, library_dir: Path) -> None:
    release_group = make_release_group(client, make_artist(client))
    url = f"/api/covers/release-group/{release_group['id']}"
    client.put(url, content=PNG, headers={"Content-Type": "image/png"})
    assert client.delete(f"/api/release-groups/{release_group['id']}").status_code == 204
    assert list((library_dir / "_covers" / "release-group").iterdir()) == []


def _loose(client: TestClient, artist: dict[str, Any], title: str, *files: Path) -> str:
    """A recording on no release group, with a file source for each file (oldest first)."""
    recording = make_recording(client, artist, title)
    for file in files:
        make_source(client, "file", uri=file, recording_id=recording["id"])
    return recording["id"]


def test_loose_recording_cover_is_the_picture_in_its_file(
    client: TestClient, audio_dir: Path, music: Path, library_dir: Path
) -> None:
    """A recording on no release group has the picture embedded in its file as its
    cover: read on the first request, stored, then versioned (and null if none)."""
    nina = make_artist(client)
    shutil.copy(audio_dir / "song.opus", music / "video.opus")  # a picture, as yt-dlp's
    id = _loose(client, nina, "Video", music / "video.opus")
    url = f"/api/covers/recording/{id}"

    # Not read yet: the URL without a version, revalidated.
    assert client.get(f"/api/recordings/{id}").json()["cover_url"] == url
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == (audio_dir / "cover.png").read_bytes()
    assert response.headers["cache-control"] == "no-cache"
    [stored] = (library_dir / "_covers" / "source").iterdir()

    # Read: versioned, cached for good, and the same wherever the recording is shown.
    cover_url = client.get(f"/api/recordings/{id}").json()["cover_url"]
    assert cover_url.startswith(f"{url}?v=")
    assert "immutable" in client.get(cover_url).headers["cache-control"]
    recordings = client.get(f"/api/artists/{nina['id']}/recordings").json()
    assert [r["cover_url"] for r in recordings] == [cover_url]
    [hit] = client.get("/api/search", params={"q": "video", "types": "recording"}).json()
    assert hit["cover_url"] == cover_url
    playlist = post(client, "/api/playlists", {"name": "Videos"})
    post(client, f"/api/playlists/{playlist['id']}/items", {"recording_id": id})
    [item] = client.get(f"/api/playlists/{playlist['id']}").json()["items"]
    assert item["recording"]["cover_url"] == cover_url
    assert item["release_group"] is None

    # Deleting the source deletes the stored picture (never the file).
    [source] = client.get(f"/api/recordings/{id}/sources").json()
    assert client.delete(f"/api/sources/{source['source']['id']}").status_code == 204
    assert not stored.exists()
    assert (music / "video.opus").exists()
    assert client.get(f"/api/recordings/{id}").json()["cover_url"] is None
    assert client.get(url).status_code == 404


def test_loose_recording_cover_jpeg_from_m4a(
    client: TestClient, audio_dir: Path, music: Path
) -> None:
    """A JPEG thumbnail in an M4A (as yt-dlp embeds it), made with ffmpeg."""
    thumbnail = music / "thumbnail.jpg"
    _ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=16x9", "-frames:v", "1", thumbnail)
    video = music / "video.m4a"
    _ffmpeg(
        *("-f", "lavfi", "-i", "sine=duration=1", "-i", thumbnail),
        *("-map", "0:a", "-map", "1:v", "-c:a", "aac", "-c:v", "copy"),
        *("-disposition:v", "attached_pic", video),
    )
    id = _loose(client, make_artist(client), "Video", video)
    response = client.get(f"/api/covers/recording/{id}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content == thumbnail.read_bytes()


def test_loose_recording_without_a_picture(
    client: TestClient, audio_dir: Path, music: Path, session: Session
) -> None:
    """No picture in the file: a 404 once, then no cover. No file (a missing one, a
    slice, a link): none, and a missing file is read once it is back."""
    nina = make_artist(client)
    shutil.copy(audio_dir / "song.m4a", music / "plain.m4a")
    plain = _loose(client, nina, "Plain", music / "plain.m4a")
    assert (
        client.get(f"/api/recordings/{plain}").json()["cover_url"]
        == f"/api/covers/recording/{plain}"
    )
    assert client.get(f"/api/covers/recording/{plain}").status_code == 404
    assert client.get(f"/api/recordings/{plain}").json()["cover_url"] is None

    shutil.copy(audio_dir / "song.opus", music / "gone.opus")
    gone = _loose(client, nina, "Gone", music / "gone.opus")
    (music / "gone.opus").rename(music / "away.opus")
    assert client.get(f"/api/covers/recording/{gone}").status_code == 404
    assert (
        client.get(f"/api/recordings/{gone}").json()["cover_url"] == f"/api/covers/recording/{gone}"
    )
    (music / "away.opus").rename(music / "gone.opus")
    assert client.get(f"/api/covers/recording/{gone}").status_code == 200

    whole = make_source(client, "file", uri=audio_dir / "song.opus")
    excerpt = make_recording(client, nina, "Excerpt")
    make_source(client, "slice", parent_id=whole["id"], start_ms=0, recording_id=excerpt["id"])
    link = make_recording(client, nina, "Link")
    make_source(client, "youtube", uri="https://youtu.be/x", recording_id=link["id"])
    for id in excerpt["id"], link["id"]:
        assert client.get(f"/api/recordings/{id}").json()["cover_url"] is None
        assert client.get(f"/api/covers/recording/{id}").status_code == 404
    whole_row = session.get(Source, uuid.UUID(whole["id"]))
    assert whole_row is not None and not whole_row.cover_checked
    assert client.get(f"/api/covers/recording/{uuid.uuid4()}").status_code == 404


def test_recording_on_a_release_group_has_its_cover(
    client: TestClient, audio_dir: Path, library_dir: Path
) -> None:
    """A recording on a release group has its cover, never the picture in its file."""
    nina = make_artist(client)
    album = make_release_group(client, nina)
    recording = make_recording(client, nina)
    make_track(client, album, recording)
    make_source(client, "file", uri=audio_dir / "song.mp3", recording_id=recording["id"])
    id = recording["id"]
    assert client.get(f"/api/recordings/{id}").json()["cover_url"] is None
    assert client.get(f"/api/covers/recording/{id}").status_code == 404
    assert not (library_dir / "_covers" / "source").exists()

    url = f"/api/covers/release-group/{album['id']}"
    cover_url = client.put(url, content=PNG, headers={"Content-Type": "image/png"}).json()
    assert client.get(f"/api/recordings/{id}").json()["cover_url"] == cover_url["cover_url"]


def test_loose_recording_cover_from_its_preferred_file(
    client: TestClient, audio_dir: Path, music: Path, library_dir: Path
) -> None:
    """The preferred source's file if it is one, else the oldest file."""
    shutil.copy(audio_dir / "song.mp3", music / "first.mp3")
    shutil.copy(audio_dir / "song.opus", music / "second.opus")
    id = _loose(client, make_artist(client), "Two", music / "first.mp3", music / "second.opus")
    first, second = [s["source"]["id"] for s in client.get(f"/api/recordings/{id}/sources").json()]
    url = f"/api/covers/recording/{id}"
    assert client.get(url).status_code == 200
    [stored] = (library_dir / "_covers" / "source").iterdir()
    assert stored.name.startswith(first)
    oldest = client.get(f"/api/recordings/{id}").json()["cover_url"]

    client.put(f"/api/recordings/{id}/preferred-source", json={"source_id": second})
    assert client.get(f"/api/recordings/{id}").json()["cover_url"] == url  # not read yet
    assert client.get(url).status_code == 200
    preferred = client.get(f"/api/recordings/{id}").json()["cover_url"]
    assert preferred.startswith(f"{url}?v=") and preferred != oldest
