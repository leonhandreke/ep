"""Radio entries whose album is in the library (or the job) from another pressing
(``ep.importers.radio_albums``; docs/plans/radio-albums-other-pressing.md), with real
Popol Vuh responses (``tests.mock_musicbrainz``: "Popol Vuh entries on other
pressings")."""

import uuid
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from ep.models import ReleaseGroup, Track
from tests.imports import _episode_data, _serve, episode_tracks, get_job, start
from tests.mock_musicbrainz import (
    AH_US,
    HOSIANNA_MANTRA,
    HOSIANNA_MANTRA_GROUP,
    HOSIANNA_MANTRA_JP,
)


def _serve_entries(
    responses: dict[str, httpx2.Response], entries: dict[int, tuple[str, str, str | None]]
) -> None:
    """The NTS fixture episode with these entries (position -> artist, title, MBID)."""
    data = _episode_data()
    results = data["embeds"]["tracklist"]["results"]
    for position, (artist, title, mbid) in entries.items():
        results[position - 1].update(artist=artist, title=title, musicbrainz_track_id=mbid)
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
    job adds one release group, from the release the first entry found; nothing is
    left out for a conflict."""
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
    on_album = session.exec(select(Track).where(Track.release_group_id == album.id)).all()
    assert tracks[2].recording_id in {track.recording_id for track in on_album}
    log = [entry["message"] for entry in get_job(client, job["id"])["log"]]
    assert not [message for message in log if message.startswith("album ")]
