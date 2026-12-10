"""Create catalogue entities through the API (radio episodes in the database), for
tests."""

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ep.models import RadioEpisode, RadioEpisodeTrack, RadioShow, RadioStation, Source, SourceKind
from ep.repositories import uri_of
from ep.settings import get_settings


def post(client: TestClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = client.post(path, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def make_artist(client: TestClient, name: str = "Nina Simone", **fields: Any) -> dict[str, Any]:
    return post(client, "/api/artists", {"name": name, **fields})


def credit(*artists: dict[str, Any], join: str = " & ") -> list[dict[str, Any]]:
    """An artist credit input for these artists, joined by ``join``."""
    return [
        {"artist_id": artist["id"], "join_phrase": join if i < len(artists) - 1 else ""}
        for i, artist in enumerate(artists)
    ]


def make_release_group(
    client: TestClient, artist: dict[str, Any], title: str = "Pastel Blues", **fields: Any
) -> dict[str, Any]:
    return post(
        client, "/api/release-groups", {"title": title, "artist_credit": credit(artist), **fields}
    )


def make_recording(
    client: TestClient, artist: dict[str, Any], title: str = "Sinnerman", **fields: Any
) -> dict[str, Any]:
    return post(
        client, "/api/recordings", {"title": title, "artist_credit": credit(artist), **fields}
    )


def make_track(
    client: TestClient,
    release_group: dict[str, Any],
    recording: dict[str, Any],
    position: int = 1,
    **fields: Any,
) -> dict[str, Any]:
    return post(
        client,
        "/api/tracks",
        {
            "release_group_id": release_group["id"],
            "recording_id": recording["id"],
            "position": position,
            **fields,
        },
    )


def radio_episode(
    session: Session,
    audio_file: str,
    entries: list[tuple[str, str, uuid.UUID | None, int | None, int | None]],
    slug: str = "night",
) -> list[RadioEpisodeTrack]:
    """An episode with an audio file (its URI) and one entry per (artist, title, recording, start,
    end), each with its slice (a recording's slice is a source of it; none without a
    start: no time given). Episodes of one file share its source."""
    show = RadioShow(station=RadioStation.nts, slug=f"show-{slug}", name="Late Night Tapes")
    file = session.exec(
        select(Source).where(Source.kind == SourceKind.file, Source.uri == audio_file)
    ).first() or Source(kind=SourceKind.file, uri=audio_file)
    episode = RadioEpisode(
        show_id=show.id,
        slug=slug,
        name=f"Episode {slug}",
        url=f"https://www.nts.live/shows/late-night/episodes/{slug}",
        broadcast_at=datetime(2025, 3, 14, tzinfo=UTC),
        source_id=file.id,
    )
    session.add_all([show, file, episode])
    session.flush()
    tracks = []
    for position, (artist, title, recording_id, start, end) in enumerate(entries, 1):
        piece = None
        if start is not None:
            piece = Source(
                kind=SourceKind.slice,
                parent_id=file.id,
                start_ms=start,
                end_ms=end,
                recording_id=recording_id,
            )
            session.add(piece)
            session.flush()
        track = RadioEpisodeTrack(
            episode_id=episode.id,
            position=position,
            artist_text=artist,
            title_text=title,
            recording_id=recording_id,
            source_id=piece.id if piece is not None else None,
        )
        session.add(track)
        tracks.append(track)
    session.commit()
    return tracks


TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


def make_source(client: TestClient, kind: str, **fields: Any) -> dict[str, Any]:
    """A source; a file's ``uri`` may be given as a path in one of the test's
    repositories (made its ``ep://`` URI)."""
    if kind == "file" and str(fields.get("uri", "")).startswith("/"):
        fields["uri"] = file_uri(client, fields["uri"])
    return post(client, "/api/sources", {"kind": kind, **fields})


def file_uri(client: TestClient, path: str | Path) -> str:
    """The ``ep://`` URI of a path in one of the repositories of the client's settings."""
    settings = cast(FastAPI, client.app).dependency_overrides[get_settings]()
    return uri_of(Path(path), settings)


def make_episode_track(
    session: Session, episode_file: dict[str, Any], recording_id: str | None, start: int
) -> RadioEpisodeTrack:
    show = session.exec(select(RadioShow)).first() or RadioShow(
        station=RadioStation.nts, slug="late-night", name="Late Night Tapes"
    )
    episode = RadioEpisode(
        show=show,
        show_id=show.id,
        slug=f"ep-{start}",
        name=f"Episode {start}",
        url=f"https://www.nts.live/shows/late-night/episodes/ep-{start}",
        broadcast_at=datetime(2025, 3, 14, tzinfo=UTC),
        source_id=uuid.UUID(episode_file["id"]),
    )
    slice_ = Source(
        kind=SourceKind.slice,
        parent_id=uuid.UUID(episode_file["id"]),
        start_ms=start,
        end_ms=start + 1000,
        recording_id=uuid.UUID(recording_id) if recording_id else None,
    )
    episode_track = RadioEpisodeTrack(
        episode=episode,
        episode_id=episode.id,
        position=1,
        artist_text="Nina Simone",
        title_text="Sinnerman",
        recording_id=slice_.recording_id,
        source=slice_,
        offset_is_estimate=True,
    )
    session.add_all([show, episode, slice_, episode_track])
    session.commit()
    return episode_track
