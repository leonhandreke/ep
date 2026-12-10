"""The demo seed: fills an empty scratch database and directory, refuses anything else."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, make_url, text
from sqlmodel import Session

from ep.db import get_session
from ep.main import app
from ep.seed import SeedError, demo_settings, seed
from ep.settings import get_settings


@pytest.fixture
def scratch_url(engine: Engine) -> Iterator[str]:
    url = engine.url.set(database="ep_test_seed")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text('DROP DATABASE IF EXISTS "ep_test_seed" WITH (FORCE)'))
        conn.execute(text('CREATE DATABASE "ep_test_seed"'))
    yield url.render_as_string(hide_password=False)
    with admin.connect() as conn:
        conn.execute(text('DROP DATABASE IF EXISTS "ep_test_seed" WITH (FORCE)'))
    admin.dispose()


def test_seed_fills_every_state(scratch_url: str, tmp_path: Path) -> None:
    library, watch = tmp_path / "library", tmp_path / "watch"
    seed(scratch_url, library, watch)
    with pytest.raises(SeedError, match="not empty"):
        seed(scratch_url, tmp_path / "other" / "library", tmp_path / "other" / "watch")
    with pytest.raises(SeedError, match="~/Music"):
        seed(scratch_url, Path.home() / "Music" / "ep-seed-test", tmp_path / "w")
    assert not (Path.home() / "Music" / "ep-seed-test").exists()

    engine = create_engine(make_url(scratch_url))
    try:
        with Session(engine) as session:
            app.dependency_overrides[get_session] = lambda: session
            settings = demo_settings(library, watch)
            app.dependency_overrides[get_settings] = lambda: settings
            with TestClient(app) as client:
                check(client)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def check(client: TestClient) -> None:
    artists = client.get("/api/artists", params={"include_radio_only": True}).json()
    names = {artist["name"]: artist for artist in artists}
    assert {"Björk", "Sigur Rós", "Laurel Halo"} <= set(names)
    bjork = names["Björk"]["id"]
    release_groups = client.get(f"/api/artists/{bjork}/release-groups").json()
    states = set()
    for release_group in release_groups:
        tracks = client.get(f"/api/release-groups/{release_group['id']}/tracks").json()
        states |= {track["playability"]["state"] for track in tracks}
        assert release_group["cover_url"]
    loose = client.get(f"/api/artists/{bjork}/recordings", params={"standalone": True}).json()
    states |= {recording["playability"]["state"] for recording in loose}
    assert states == {"file", "slice", "radio_excerpt", "file_missing", "link_only", "no_source"}
    [show] = client.get("/api/radio/shows").json()
    episodes = client.get(f"/api/radio/shows/{show['id']}/episodes").json()
    episode_details = [client.get(f"/api/radio/episodes/{e['id']}").json() for e in episodes]
    entries = [entry for detail in episode_details for entry in detail["tracks"]]
    assert {entry["offset_is_estimate"] for entry in entries} == {True, False}
    assert {entry["state"] for entry in entries} == {"in_library", "excerpt_only", "not_matched"}
    # Every format a client decodes, each in what plays.
    playbacks = [detail["playback"] for detail in episode_details] + [
        track["playability"]["playback"]
        for artist in artists
        for release_group in client.get(f"/api/artists/{artist['id']}/release-groups").json()
        for track in client.get(f"/api/release-groups/{release_group['id']}/tracks").json()
    ]
    playbacks += [recording["playability"]["playback"] for recording in loose]
    assert {(p["media_type"], p["codec"]) for p in playbacks if p} == {
        ("audio/flac", "flac"),
        ("audio/mp4", "aac"),
        ("audio/mpeg", "mp3"),
        ("audio/ogg", "vorbis"),
        ("audio/ogg", "opus"),
        ("audio/webm", "opus"),
    }
    jobs = client.get("/api/imports").json()
    assert {job["state"] for job in jobs} == {
        "queued",
        "running",
        "needs_review",
        "failed",
        "done",
    }
    # A long radio tracklist to review, few entries uncertain.
    long_lists = [
        client.get(f"/api/imports/{job['id']}").json()["proposal"]
        for job in jobs
        if job["state"] == "needs_review" and job["kind"] == "nts"
    ]
    assert any(len(p["radio"]["entries"]) >= 30 and 0 < len(p["issues"]) <= 5 for p in long_lists)
    details = client.get(f"/api/entity-details/artist/{bjork}").json()
    assert any(link["target"] is None for link in details["note"]["links"])  # a broken link
    assert details["tags"]
    [playlist] = client.get("/api/playlists").json()
    items = client.get(f"/api/playlists/{playlist['id']}").json()["items"]
    assert [item["kind"] for item in items] == ["recording", "episode_track", "recording"]
    assert items[0]["release_group"] and all(item["playback"] for item in items)
    summary = client.get("/api/server").json()
    assert summary["counts"]["radio_only_artists"] == 2
