"""Mixcloud import end to end: the saved API responses, fake downloads and radio rows."""

from typing import Any

import httpx2
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ep.metadata.mixcloud import API
from ep.models import (
    EntityTag,
    EntityType,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    Source,
    SourceKind,
    Tag,
)
from ep.repositories import local_path
from ep.settings import Settings
from tests.fakes import MIXCLOUD_NO_TRACKLIST, MIXCLOUD_TRACKLIST, FakeYtDlp
from tests.imports import count, episode_tracks, get_job, review


def start(client: TestClient, url: str) -> dict[str, Any]:
    response = client.post("/api/imports", json={"kind": "mixcloud", "input": url})
    assert response.status_code == 201, response.text
    return response.json()


def test_cloudcast_without_tracklist(
    client: TestClient,
    session: Session,
    run_mixcloud: Any,
    ytdlp: FakeYtDlp,
    settings: Settings,
) -> None:
    """A cloudcast with no tracklist is the episode with its audio and no entries; it
    plays as a whole."""
    job = start(
        client,
        "https://www.mixcloud.com/LeFtOoO/"
        "1116-new-novelist-hidden-spheres-wonky-logic-jameszoo-dopplereffekt-skee-mask-ssslip/",
    )
    assert job["input"] == MIXCLOUD_NO_TRACKLIST  # canonical: lowercase
    run_mixcloud()
    job = get_job(client, job["id"])
    assert job["state"] == "done", job["log"]
    assert job["proposal"]["issues"] == []
    assert any("no tracklist" in entry["message"] for entry in job["log"])
    assert ytdlp.downloads == [MIXCLOUD_NO_TRACKLIST]

    show = session.exec(select(RadioShow)).one()
    assert (show.station, show.slug, show.name) == ("mixcloud", "leftooo", "Lefto Early Bird")
    assert show.description == "Follow me on Insta @lefto_early_bird"
    assert show.image_uri and local_path(show.image_uri, settings).is_file()
    episode = session.exec(select(RadioEpisode)).one()
    assert episode.url == MIXCLOUD_NO_TRACKLIST and episode.show_id == show.id
    assert episode.name.startswith("#1116 NEW NOVELIST / HIDDEN SPHERES")
    assert episode.broadcast_at and episode.broadcast_at.isoformat() == "2026-12-07T08:04:52+00:00"
    assert episode.image_uri and local_path(episode.image_uri, settings).is_file()
    tags = session.exec(
        select(Tag.name)
        .join(EntityTag)
        .where(
            EntityTag.entity_type == EntityType.radio_episode,
            EntityTag.entity_id == episode.id,
        )
    ).all()
    assert sorted(tags) == ["deep techno", "electronica", "house", "jazz", "rap"]

    # Sources: mixcloud (the page) -> file, no slices.
    file = session.get_one(Source, episode.source_id)
    assert file.kind is SourceKind.file and file.managed and file.children == []
    path = local_path(file.uri or "", settings)
    assert path.parent == settings.library_dir / "_radio" / "Mixcloud" / "Lefto Early Bird"
    assert path.name.startswith("2026-12-07 #1116 NEW NOVELIST _ HIDDEN SPHERES")
    assert path.is_file()
    assert file.parent is not None and file.parent.kind is SourceKind.mixcloud
    assert file.parent.uri == MIXCLOUD_NO_TRACKLIST
    assert count(session, RadioEpisodeTrack) == 0 and count(session, Recording) == 0

    detail = client.get(f"/api/radio/episodes/{episode.id}").json()
    assert detail["tracks"] == [] and detail["playback"] is not None

    # Importing it again updates the episode, nothing more.
    client.post(f"/api/imports/{job['id']}/retry")
    run_mixcloud()
    assert get_job(client, job["id"])["state"] == "done"
    assert (count(session, RadioShow), count(session, RadioEpisode)) == (1, 1)
    assert count(session, Source) == 2


def test_cloudcast_with_tracklist(
    client: TestClient, session: Session, run_mixcloud: Any, settings: Settings
) -> None:
    """Track sections are entries, sliced from their start to the next section's (a
    chapter ends the track before it), matched by text: new loose recordings here."""
    job = start(client, MIXCLOUD_TRACKLIST.rstrip("/") + "?utm_source=x")
    assert job["input"] == MIXCLOUD_TRACKLIST
    run_mixcloud()
    job = get_job(client, job["id"])
    assert job["state"] == "done", job["log"]

    show = session.exec(select(RadioShow)).one()
    assert (show.station, show.slug, show.name) == ("mixcloud", "jazzysport", "jazzysport")
    episode = session.exec(select(RadioEpisode)).one()
    assert episode.name == "Radio Catalysts - Wonderful Noise Special  July 20 2012"
    file = session.get_one(Source, episode.source_id)
    assert local_path(file.uri or "", settings).name == (
        "2012-08-07 Radio Catalysts - Wonderful Noise Special  July 20 2012.opus"
    )

    tracks = episode_tracks(session)
    assert [(t.artist_text, t.title_text) for _, t in sorted(tracks.items())] == [
        ("Quasimoto", "The Exclusive"),
        ("House Shoes", "Castles (The Sky Is Ours) (feat Jimetta Rose)"),
        ("Shafiq Husayn", "Electra (intro)"),
        ("Shafiq Husayn", "Nirvana"),
        ("Renaissance", "The Blues"),
        ("Julien Dyne", "Layer feat. Mara TK"),
    ]
    ranges = []
    for _, track in sorted(tracks.items()):
        assert not track.offset_is_estimate and track.recording_id is not None
        slice_ = session.get_one(Source, track.source_id)
        assert slice_.kind is SourceKind.slice and slice_.parent_id == file.id
        assert slice_.recording_id == track.recording_id
        ranges.append((slice_.start_ms, slice_.end_ms))
    assert ranges == [
        (0, 105_000),
        (294_000, 474_000),
        (1_038_000, 1_071_000),
        (1_071_000, 1_257_000),
        (1_437_000, 1_668_000),
        (2_280_000, 2_511_000),
    ]
    assert count(session, Recording) == 6

    # Importing it again keeps the entries' recordings and slices.
    before = {p: (t.recording_id, t.source_id) for p, t in tracks.items()}
    client.post(f"/api/imports/{job['id']}/retry")
    run_mixcloud()
    assert get_job(client, job["id"])["state"] == "done"
    session.expire_all()
    assert {p: (t.recording_id, t.source_id) for p, t in episode_tracks(session).items()} == before
    assert count(session, Recording) == 6


def test_fetch_failures_are_issues(
    client: TestClient, session: Session, run_mixcloud: Any, responses: dict[str, httpx2.Response]
) -> None:
    asked = f"{API}#jazzysport/radio-catalysts-wonderful-noise-special-july-20-2012"
    responses[asked] = httpx2.Response(503, content=b"down")
    job = start(client, MIXCLOUD_TRACKLIST)
    run_mixcloud()
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review"
    [issue] = job["proposal"]["issues"]
    assert (issue["kind"], issue["choices"], issue["blocking"]) == ("fetch_failed", ["retry"], True)
    responses[asked] = httpx2.Response(200, json={"errors": [{"message": "Unknown field"}]})
    review(client, job["id"], {"issue_id": issue["id"], "choice": "retry"})
    run_mixcloud()
    [issue] = get_job(client, job["id"])["proposal"]["issues"]
    assert issue["kind"] == "unexpected_response" and "Unknown field" in issue["message"]
    responses[asked] = httpx2.Response(200, json={"data": {"cloudcastLookup": None}})
    client.post(f"/api/imports/{job['id']}/retry")
    run_mixcloud()
    [issue] = get_job(client, job["id"])["proposal"]["issues"]
    assert issue["kind"] == "metadata_not_found"
    assert count(session, RadioEpisode) == 0


def test_download_failure_is_an_issue(
    client: TestClient, session: Session, run_mixcloud: Any, ytdlp: FakeYtDlp
) -> None:
    ytdlp.failing_downloads.add(MIXCLOUD_NO_TRACKLIST)
    job = start(client, MIXCLOUD_NO_TRACKLIST)
    run_mixcloud()
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review"
    [issue] = [i for i in job["proposal"]["issues"] if i["kind"] == "download_failed"]
    assert issue["blocking"] and count(session, RadioEpisode) == 0
    ytdlp.failing_downloads.clear()
    review(client, job["id"], {"issue_id": issue["id"], "choice": "retry"})
    run_mixcloud()
    assert get_job(client, job["id"])["state"] == "done"
    assert count(session, RadioEpisode) == 1


def test_only_cloudcast_urls_are_accepted(client: TestClient) -> None:
    for url in ("https://www.mixcloud.com/LeFtOoO/", "https://www.mixcloud.com/discover/jazz/"):
        response = client.post("/api/imports", json={"kind": "mixcloud", "input": url})
        assert response.status_code == 422, url
        assert "Mixcloud" in response.text
    classified = client.get("/api/links/classify", params={"url": MIXCLOUD_TRACKLIST}).json()
    assert classified["import_kind"] == "mixcloud"
    assert classified["link_kind"] == "mixcloud_cloudcast"
