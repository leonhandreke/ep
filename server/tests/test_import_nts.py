"""NTS import end to end: the saved API responses, fake downloads and radio rows."""

import json
import uuid
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from procrastinate.testing import InMemoryConnector
from sqlmodel import Session, select

from ep import fingerprint
from ep.importers.framework import Importer
from ep.importers.mb_releases import pick_release
from ep.importers.musicbrainz import import_release
from ep.importers.nts import NtsImporter
from ep.metadata.musicbrainz import PATIENT, MBRelease
from ep.models import (
    Artist,
    EntityType,
    ExternalId,
    ImportKind,
    MusicBrainzLookup,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
    Track,
)
from ep.repositories import local_path
from ep.settings import Settings
from tests.fakes import (
    NTS_EPISODE,
    NTS_EPISODE_API,
    NTS_SOUNDCLOUD,
    FakeYtDlp,
    nts_transport,
    png_bytes,
)
from tests.imports import (
    ENTRIES,
    EVANGELINE_ISRC,
    LIMBO_POSITION,
    _episode_data,
    _serve,
    count,
    episode_tracks,
    get_job,
    review,
    run_queued,
    start,
)
from tests.mock_acoustid import MockAcoustId, fake_fpcalc
from tests.mock_musicbrainz import (
    ALCHEMY,
    AREA_GREEN_LIGHT,
    CUCURRUCUCU,
    CUCURRUCUCU_IGLESIAS,
    DORIS,
    FLOATING_POINTS,
    HABLE_CON_ELLA,
    MISSA_HUMANA,
    MOVEMENT_1,
    MOVEMENT_1_DJ_MIX,
    MOVEMENT_1_ISRC,
    PROMISES_RELEASE,
    PROMISES_RELEASE_GROUP,
    STONE_CIRCLE,
    STONE_CIRCLE_MERGED,
    WORLDS_APART,
    MockMusicBrainz,
    fixture,
)


def test_import_episode(
    client: TestClient,
    session: Session,
    run_nts: Any,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    settings: Settings,
) -> None:
    recordings_before, artists_before = count(session, Recording), count(session, Artist)
    job = start(client)
    run_nts()
    job = get_job(client, job["id"])
    proposal = job["proposal"]

    # Applied, with the one uncertain entry ("Limbo": two equally good recordings) left
    # out for review: a non-blocking issue, the job back in the inbox.
    assert job["state"] == "needs_review", job["log"]
    [issue] = proposal["issues"]
    assert issue["kind"] == "uncertain_recording" and not issue["blocking"]
    assert issue["subject"]["label"] == f"{LIMBO_POSITION}. Limbo — YMO"
    assert {c["id"] for c in issue["candidates"]} == {r["id"] for r in library["limbos"]}
    assert ytdlp.downloads == [NTS_SOUNDCLOUD]

    radio = proposal["radio"]
    assert radio["episode"]["genres"] == ["Folk", "Ambient", "Indie Rock", "Dream Pop"]
    assert radio["episode"]["location"] == "Paris"
    assert len(radio["entries"]) == ENTRIES

    show = session.exec(select(RadioShow)).one()
    assert (show.station, show.slug, show.name) == ("nts", "early-bird-show-w-pam", show.name)
    assert show.name == "The Early Bird Show w/ PAM"
    assert show.image_uri and local_path(show.image_uri, settings).is_file()
    episode = session.exec(select(RadioEpisode)).one()
    assert episode.url == NTS_EPISODE and episode.show_id == show.id
    assert episode.name == "The Early Bird Show w/ PAM & Alice"
    assert episode.broadcast_at and episode.broadcast_at.isoformat() == "2026-11-12T07:00:00+00:00"
    assert episode.image_uri and local_path(episode.image_uri, settings).is_file()

    # Sources: nts (the episode page) -> soundcloud -> file -> a slice per timed entry.
    file = session.get_one(Source, episode.source_id)
    assert file.kind is SourceKind.file and file.managed and file.recording_id is None
    path = local_path(file.uri or "", settings)
    assert path == settings.library_dir / "_radio" / "NTS" / "The Early Bird Show w_ PAM" / (
        "2026-11-12 The Early Bird Show w_ PAM & Alice.opus"
    )
    assert path.is_file()
    assert file.parent is not None and file.parent.kind is SourceKind.soundcloud
    assert file.parent.uri == NTS_SOUNDCLOUD
    assert file.parent.parent is not None and file.parent.parent.kind is SourceKind.nts
    assert file.parent.parent.uri == NTS_EPISODE

    tracks = episode_tracks(session)
    assert sorted(tracks) == list(range(1, ENTRIES + 1))
    assert all(t.source_id is not None for t in tracks.values())  # every entry has a time
    first = tracks[1]
    assert (first.artist_text, first.title_text, first.offset_is_estimate) == (
        "Nigel Peake",
        "NORTH SIX PARTS",
        True,
    )
    assert first.source is not None
    assert (first.source.start_ms, first.source.end_ms) == (8000, 430000)
    assert not tracks[2].offset_is_estimate

    # Matched: by ISRC to the album recording, fuzzy to the loose recording.
    evangeline = next(t for t in tracks.values() if t.title_text == "Evangeline")
    assert str(evangeline.recording_id) == library["evangeline"]["id"]
    ruth = tracks[5]
    assert str(ruth.recording_id) == library["ruth"]["id"]
    # Uncertain: no recording yet, but its slice is there (playable from the tracklist).
    limbo = tracks[LIMBO_POSITION]
    assert limbo.recording_id is None and limbo.source is not None
    assert limbo.source.recording_id is None
    # The rest are new standalone recordings, each with its slice.
    # (and the other three tracks of The Route, the EP of "Doris", found by the station's
    # exact text though played for 0:22)
    assert count(session, Recording) == recordings_before + ENTRIES - 3 + 3
    doris = session.get_one(Recording, tracks[2].recording_id)
    assert doris.mbid == uuid.UUID(DORIS)
    assert [t.release_group.title for t in doris.tracks] == ["The Route"]
    # Only on another artist's DJ mix: the MBID, no album.
    angotti = session.get_one(Recording, tracks[27].recording_id)
    assert (angotti.mbid, angotti.tracks) == (uuid.UUID(WORLDS_APART), [])
    new_artists = count(session, Artist) - artists_before
    # One per new recording: matched recordings keep their credit (no "The Cocteau Twins").
    assert new_artists == ENTRIES - 3
    for track in tracks.values():
        if track.recording_id is not None:
            assert track.source is not None and track.source.recording_id == track.recording_id

    # External IDs: ISRC, Deezer, ACRCloud and the NTS uid on the recordings.
    ids = set(
        session.exec(
            select(ExternalId.scheme, ExternalId.value).where(
                ExternalId.entity_type == EntityType.recording,
                ExternalId.entity_id == evangeline.recording_id,
            )
        ).all()
    )
    assert ("isrc", EVANGELINE_ISRC) in ids
    assert ("deezer", "2286152") in ids
    assert ("nts", "147f7f38-e242-4312-b25c-1d2dd3a5920b") in ids
    peake = session.get_one(Recording, first.recording_id)
    assert peake.mbid is None and peake.length_ms is None
    # A library recording without an MBID, matched by text, gains the entry's MBID (as
    # artists and release groups do); a new one has it.
    assert session.get_one(Recording, ruth.recording_id).mbid == uuid.UUID(
        "15c4306c-0eec-424c-a5c0-a506bec52320"
    )
    ackerman = session.get_one(Recording, tracks[6].recording_id)
    assert ackerman.mbid == uuid.UUID("ba534795-89e5-4da2-af32-fe5b10de3b92")

    # Answering the issue adds the entry; nothing else is created or downloaded again.
    counts = {model: count(session, model) for model in (Recording, Artist, Source, ExternalId)}
    review(
        client,
        job["id"],
        {
            "issue_id": issue["id"],
            "choice": "pick_candidate",
            "candidate_id": library["limbos"][1]["id"],
        },
    )
    run_nts()
    assert get_job(client, job["id"])["state"] == "done"
    assert ytdlp.downloads == [NTS_SOUNDCLOUD]
    session.expire_all()
    limbo = episode_tracks(session)[LIMBO_POSITION]
    assert str(limbo.recording_id) == library["limbos"][1]["id"]
    assert limbo.source is not None and limbo.source.recording_id == limbo.recording_id
    assert count(session, Recording) == counts[Recording]
    assert count(session, Artist) == counts[Artist]
    assert count(session, Source) == counts[Source]

    # Importing the episode again updates it, never duplicates.
    counts[ExternalId] = count(session, ExternalId)
    start(client, NTS_EPISODE)
    run_nts()
    assert count(session, RadioEpisode) == count(session, RadioShow) == 1
    assert count(session, RadioEpisodeTrack) == ENTRIES
    for model, before in counts.items():
        assert count(session, model) == before, model
    assert ytdlp.downloads == [NTS_SOUNDCLOUD]


def test_entry_answer_and_manual_edits_survive_reimport(
    client: TestClient, session: Session, run_nts: Any, library: dict[str, Any]
) -> None:
    start(client)
    run_nts()
    episode = session.exec(select(RadioEpisode)).one()
    tracks = episode_tracks(session)
    # The fake download is a second long: as long as the real episode, for the ranges.
    assert episode.source is not None
    episode.source.duration_ms = 3_600_000
    session.commit()
    # Re-point an entry by hand and adjust its range.
    target = library["limbos"][0]
    entry = tracks[3]
    response = client.patch(
        f"/api/radio/episode-tracks/{entry.id}",
        json={"recording_id": target["id"], "start_ms": 450000, "end_ms": 800000},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["recording"]["id"] == target["id"]
    assert (body["start_ms"], body["end_ms"], body["offset_is_estimate"]) == (450000, 800000, False)
    assert body["in_library"] is False
    assert body["playback"]["start_ms"] == 450000
    # Imported again: the edit stands.
    start(client, NTS_EPISODE)
    run_nts()
    session.expire_all()
    entry = episode_tracks(session)[3]
    assert str(entry.recording_id) == target["id"]
    assert entry.source is not None and (entry.source.start_ms, entry.source.end_ms) == (
        450000,
        800000,
    )
    assert count(session, RadioEpisodeTrack) == ENTRIES
    # Un-matched by hand.
    response = client.patch(f"/api/radio/episode-tracks/{entry.id}", json={"recording_id": None})
    assert response.status_code == 200
    assert response.json()["recording"] is None
    response = client.patch(f"/api/radio/episode-tracks/{entry.id}", json={"end_ms": 1})
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "type": "value_error",
            "loc": ["body", "end_ms"],
            "msg": "must be after start_ms",
            "input": 1,
        }
    ]
    assert entry.episode_id == episode.id
    # A track without a range gets a slice only with a start.
    untimed = episode_tracks(session)[5]
    untimed.source_id = None  # as a track the station gave no time
    session.commit()
    response = client.patch(f"/api/radio/episode-tracks/{untimed.id}", json={"end_ms": 1000})
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {
            "type": "not_found",
            "loc": ["body", "start_ms"],
            "msg": "required for a track without a range",
            "input": None,
        }
    ]


def test_fetch_failures_are_issues(
    client: TestClient, session: Session, run_nts: Any, responses: dict[str, httpx2.Response]
) -> None:
    responses[NTS_EPISODE_API] = httpx2.Response(503, content=b"down")
    job = start(client)
    run_nts()
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review"
    [issue] = job["proposal"]["issues"]
    assert (issue["kind"], issue["choices"], issue["blocking"]) == ("fetch_failed", ["retry"], True)
    responses[NTS_EPISODE_API] = httpx2.Response(200, content=b'{"name": "changed"}')
    review(client, job["id"], {"issue_id": issue["id"], "choice": "retry"})
    run_nts()
    [issue] = get_job(client, job["id"])["proposal"]["issues"]
    assert issue["kind"] == "unexpected_response"
    assert "embeds: Field required" in issue["message"]
    responses[NTS_EPISODE_API] = httpx2.Response(404, content=b"not found")
    client.post(f"/api/imports/{job['id']}/retry")
    run_nts()
    [issue] = get_job(client, job["id"])["proposal"]["issues"]
    assert issue["kind"] == "metadata_not_found"
    assert count(session, RadioEpisode) == 0


def test_download_failure_is_an_issue(
    client: TestClient, session: Session, run_nts: Any, ytdlp: FakeYtDlp
) -> None:
    ytdlp.failing_downloads.add(NTS_SOUNDCLOUD)
    job = start(client)
    run_nts()
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review"
    [issue] = [i for i in job["proposal"]["issues"] if i["kind"] == "download_failed"]
    assert issue["choices"] == ["retry", "skip"] and issue["blocking"]
    assert count(session, RadioEpisode) == 0
    ytdlp.failing_downloads.clear()
    review(client, job["id"], {"issue_id": issue["id"], "choice": "retry"})
    run_nts()
    assert get_job(client, job["id"])["state"] == "done"
    assert count(session, RadioEpisodeTrack) == ENTRIES


def test_untimed_episode_gets_its_audio(
    client: TestClient,
    session: Session,
    run_nts: Any,
    ytdlp: FakeYtDlp,
    responses: dict[str, httpx2.Response],
) -> None:
    """An episode whose tracklist has no times at all (no entry needs the audio for a
    slice) still downloads its audio and plays it as a whole."""
    data = _episode_data()
    for entry in data["embeds"]["tracklist"]["results"]:
        entry.update(offset=None, duration=None, offset_estimate=None, duration_estimate=None)
    _serve(responses, data)
    job = start(client)
    run_nts()
    assert get_job(client, job["id"])["state"] in ("done", "needs_review")
    assert ytdlp.downloads == [NTS_SOUNDCLOUD]

    episode = session.exec(select(RadioEpisode)).one()
    assert episode.source_id is not None
    file = session.get_one(Source, episode.source_id)
    assert file.kind is SourceKind.file and file.managed and file.recording_id is None
    assert file.children == []
    tracks = episode_tracks(session)
    assert len(tracks) == ENTRIES
    assert all(t.source_id is None for t in tracks.values())


def test_entries_get_their_musicbrainz_albums(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """An entry whose recording is on a MusicBrainz album gets the album (with all its
    tracks and its cover) as a radio-only release group; entries found but on no album
    to add, or whose ISRC's recording does not fit the text, stay loose tracks (with the
    recording's MBID if it was found for sure)."""
    data = _episode_data()
    results = data["embeds"]["tracklist"]["results"]
    # By MBID: "Movement 1" is on "Promises" and on an older compilation.
    results[2].update(artist="Floating Points", title="Movement 1", musicbrainz_track_id=MOVEMENT_1)
    results[2].pop("isrc_id", None)
    # By search: the hit fits, but MusicBrainz knows no release of it (404).
    results[0].update(artist="Floating Points & Pharoah Sanders", title="Movement 1")
    # By search: on a Various Artists compilation only: the recording without it.
    results[1].update(artist="Dolly Collins", title="Missa Humana (excerpt)", duration=170)
    # By ISRC: the ISRC's recording is not this text.
    results[3].update(isrc_id=MOVEMENT_1_ISRC)
    _serve(responses, data)
    cover_url = f"https://coverartarchive.org/release/{PROMISES_RELEASE}/front-1200"
    responses[cover_url] = httpx2.Response(200, content=png_bytes())
    job = start(client)
    run_nts()

    tracks = episode_tracks(session)
    movement = session.get_one(Recording, tracks[3].recording_id)
    assert movement.mbid == uuid.UUID(MOVEMENT_1)
    [promises] = session.exec(
        select(ReleaseGroup).where(ReleaseGroup.mbid == uuid.UUID(PROMISES_RELEASE_GROUP))
    ).all()
    assert promises.release_mbid == uuid.UUID(PROMISES_RELEASE)
    assert len(promises.tracks) == 9
    first = next(t for t in promises.tracks if (t.disc, t.position) == (1, 1))
    assert first.recording_id == movement.id
    assert promises.cover_uri is not None
    detail = client.get(f"/api/release-groups/{promises.id}").json()
    assert detail["radio_only"] is True and detail["cover_url"]
    # The other entries stay loose: no other release group was added.
    assert count(session, ReleaseGroup) == 2  # and the library's Cocteau Twins album
    for position in (1, 4):
        recording_id = tracks[position].recording_id
        assert recording_id is not None
        assert not session.exec(select(Track).where(Track.recording_id == recording_id)).all()
    assert session.get_one(Recording, tracks[4].recording_id).mbid is None
    # The recording found without an album: its MBID (not of a DJ-mix-only hit).
    assert session.get_one(Recording, tracks[2].recording_id).mbid == uuid.UUID(MISSA_HUMANA)
    # The only recording that is the station's exact text, on a DJ mix only: its MBID,
    # no album.
    assert session.get_one(Recording, tracks[1].recording_id).mbid == uuid.UUID(MOVEMENT_1_DJ_MIX)
    # Each entry's lookup is stored, logged and in the tracklist.
    lookups = {
        position: track.musicbrainz_lookup
        for position, track in tracks.items()
        if position in (1, 2, 3, 4, 8)
    }
    assert lookups == {
        1: MusicBrainzLookup.no_album,  # only a DJ-mix recording fits: no album
        2: MusicBrainzLookup.no_album,
        3: MusicBrainzLookup.album,
        4: MusicBrainzLookup.rejected,  # the ISRC's recording does not fit
        8: MusicBrainzLookup.in_library,  # Evangeline, on the library's album
    }
    assert tracks[3].musicbrainz_lookup_detail == (
        f"by MBID: Movement 1 ({MOVEMENT_1}), on Promises — Floating Points, Pharoah "
        "Sanders & The London Symphony Orchestra"
    )
    log = [e["message"] for e in get_job(client, job["id"])["log"]]
    assert (
        f"3. Floating Points — Movement 1: MusicBrainz album: {tracks[3].musicbrainz_lookup_detail}"
        in log
    )

    # The album's artist is radio-only; its albums column has the album, marked.
    artist = session.exec(select(Artist).where(Artist.mbid == uuid.UUID(FLOATING_POINTS))).one()
    assert client.get(f"/api/artists/{artist.id}").json()["radio_only"] is True
    url = f"/api/artists/{artist.id}/release-groups?include_radio_only=true"
    assert [(rg["id"], rg["radio_only"]) for rg in client.get(url).json()] == [
        (str(promises.id), True)
    ]
    # The tracklist shows the album's cover for the entry.
    episode = client.get(f"/api/radio/episodes/{tracks[3].episode_id}").json()
    assert episode["tracks"][2]["cover_url"] == detail["cover_url"]
    assert episode["tracks"][2]["musicbrainz_lookup"] == "album"
    assert episode["tracks"][2]["musicbrainz_lookup_detail"].startswith("by MBID: Movement 1")

    # Importing again adds nothing.
    counts = {model: count(session, model) for model in (ReleaseGroup, Track, Recording, Artist)}
    start(client, NTS_EPISODE)
    run_nts()
    for model, before in counts.items():
        assert count(session, model) == before, model


def test_pick_release() -> None:
    def release(
        id: str,
        primary: str | None,
        secondary: list[str],
        date: str | None,
        group: str,
        artist: str | None = None,
    ) -> MBRelease:
        credit = [{"name": "A", "artist": {"id": artist, "name": "A", "sort-name": "A"}}]
        return MBRelease.model_validate(
            {
                "id": id,
                "title": id,
                "status": "Official",
                "date": date,
                "artist-credit": credit if artist else [],
                "release-group": {
                    "id": group,
                    "title": group,
                    "primary-type": primary,
                    "secondary-types": secondary,
                    "first-release-date": date,
                },
            }
        )

    ids = [str(uuid.UUID(int=n)) for n in range(10)]
    single = release(ids[0], "Single", [], "2001", ids[5])
    compilation = release(ids[1], "Album", ["Compilation"], "1999", ids[6])
    album = release(ids[2], "Album", [], "2003", ids[7])
    reissue = release(ids[3], "Album", [], "2010", ids[7])
    live = release(ids[4], "Album", ["Live"], "2000", ids[8])
    candidates = [single, compilation, reissue, album, live]
    # Albums before singles, never compilations or live albums, the oldest release.
    assert pick_release(candidates, {}) == album
    # The library has the album from the reissue: only that one.
    assert pick_release(candidates, {uuid.UUID(ids[7]): uuid.UUID(ids[3])}) == reissue
    # ... from a release the recording is not on: the single.
    assert pick_release(candidates, {uuid.UUID(ids[7]): uuid.UUID(ids[9])}) == single
    assert pick_release([compilation, live], {}) is None
    # Without a studio release, a compilation of the recording's artist (not another's).
    artist, other = uuid.UUID(int=100), uuid.UUID(int=101)
    own = release(ids[9], "Album", ["Compilation"], "2005", ids[9], artist=str(artist))
    others = release(ids[4], "Album", ["Compilation"], "1990", ids[8], artist=str(other))
    assert pick_release([compilation, own, others, live], {}, {artist}) == own
    assert pick_release([compilation, own, others, live], {}) is None
    assert pick_release([own, album], {}, {artist}) == album


class _DownMusicBrainz(MockMusicBrainz):
    """MusicBrainz answering every request with 503 "busy" (``down``), else as the
    fixtures."""

    def __init__(self) -> None:
        super().__init__()
        self.down = True

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if not self.down:
            return super()._handle(request)
        self.requests.append(request)
        return httpx2.Response(503, json={"error": "The MusicBrainz web server is busy."})


def test_episode_imports_without_albums_when_musicbrainz_fails(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """MusicBrainz down: every entry is still looked up (once each, once the client's
    retries ran out), the episode imports without albums, and a non-blocking issue
    says so; a retry once MusicBrainz is back adds the albums."""
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(artist="Floating Points", title="Movement 1", musicbrainz_track_id=MOVEMENT_1)
    entry.pop("isrc_id", None)
    _serve(responses, data)
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    musicbrainz = _DownMusicBrainz()
    job = start(client)
    run_queued(session, job_queue, settings, musicbrainz, importers)
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review"
    assert count(session, RadioEpisodeTrack) == ENTRIES
    assert count(session, ReleaseGroup) == 1  # the library's
    # Every entry was tried (the library's Evangeline is on its album already): the
    # first request rode out the client's retries, then each was sent once.
    looked_up = ENTRIES - 1
    assert len(musicbrainz.limiter.pauses) == PATIENT.max_retries or (
        sum(musicbrainz.limiter.pauses) > PATIENT.max_wait / 2
    )
    assert any(
        f"album lookup failed for {looked_up} of {ENTRIES} entries" in entry["message"]
        for entry in job["log"]
    )
    [issue] = [i for i in job["proposal"]["issues"] if i["kind"] == "fetch_failed"]
    assert (issue["blocking"], issue["choices"]) == (False, ["retry", "skip"])
    assert episode_tracks(session)[3].musicbrainz_lookup is MusicBrainzLookup.unavailable
    assert issue["subject"] == {
        "type": "radio_episode",
        "key": NTS_EPISODE,
        "label": "MusicBrainz albums",
    }

    musicbrainz.down = False
    assert client.post(f"/api/imports/{job['id']}/retry").status_code == 200
    run_queued(session, job_queue, settings, musicbrainz, importers)
    job = get_job(client, job["id"])
    assert not [i for i in job["proposal"]["issues"] if i["kind"] == "fetch_failed"]
    session.expire_all()
    [track] = session.exec(
        select(Track).where(Track.recording_id == episode_tracks(session)[3].recording_id)
    ).all()
    assert track.release_group.mbid == uuid.UUID(PROMISES_RELEASE_GROUP)
    assert episode_tracks(session)[3].musicbrainz_lookup is MusicBrainzLookup.album


def test_album_lookups_left_out_can_be_skipped(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
) -> None:
    importers: dict[ImportKind, Importer] = {ImportKind.nts: NtsImporter(ytdlp, nts_transport())}
    job = start(client)
    run_queued(session, job_queue, settings, _DownMusicBrainz(), importers)
    [issue] = [
        i for i in get_job(client, job["id"])["proposal"]["issues"] if i["kind"] == "fetch_failed"
    ]
    review(client, job["id"], {"issue_id": issue["id"], "choice": "skip"})
    run_queued(session, job_queue, settings, _DownMusicBrainz(), importers)
    [issue] = [
        i for i in get_job(client, job["id"])["proposal"]["issues"] if i["kind"] == "fetch_failed"
    ]
    assert issue["answer"]["choice"] == "skip"


class _NoReleasesMusicBrainz(MockMusicBrainz):
    """MusicBrainz as before it knew any release of the recordings."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/2/release" and "recording" in request.url.params:
            self.requests.append(request)
            return httpx2.Response(404, content=b'{"error": "Not Found"}')
        return super()._handle(request)


def test_reimport_adds_albums_to_entries_imported_before(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(artist="Floating Points", title="Movement 1", musicbrainz_track_id=MOVEMENT_1)
    entry.pop("isrc_id", None)
    _serve(responses, data)
    cover_url = f"https://coverartarchive.org/release/{PROMISES_RELEASE}/front-1200"
    responses[cover_url] = httpx2.Response(200, content=png_bytes())
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, _NoReleasesMusicBrainz(), importers)
    recording_id = episode_tracks(session)[3].recording_id
    assert recording_id is not None
    assert count(session, ReleaseGroup) == 1  # the library's

    # Imported again (as an episode imported before albums were looked up): the entry
    # keeps its recording, which becomes the album's track.
    start(client, NTS_EPISODE)
    run_queued(session, job_queue, settings, MockMusicBrainz(), importers)
    session.expire_all()
    assert episode_tracks(session)[3].recording_id == recording_id
    [track] = session.exec(select(Track).where(Track.recording_id == recording_id)).all()
    assert track.release_group.mbid == uuid.UUID(PROMISES_RELEASE_GROUP)
    assert track.release_group.cover_uri is not None
    assert count(session, ReleaseGroup) == 3  # and The Route, Doris's EP


class _MergesUnknownMusicBrainz(MockMusicBrainz):
    """MusicBrainz as the import saw it before it followed merged MBIDs: the merged
    "Stone Circle" on no release (its lookup a 404)."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == f"/ws/2/recording/{STONE_CIRCLE_MERGED}":
            self.requests.append(request)
            return httpx2.Response(404, content=b'{"error": "Not Found"}')
        return super()._handle(request)


def _stone_circle_episode(responses: dict[str, httpx2.Response]) -> None:
    """The episode with Third Ear Band's "Stone Circle" as its 3rd entry, by the MBID
    MusicBrainz has merged into another recording."""
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(
        artist="Third Ear Band", title="Stone Circle", musicbrainz_track_id=STONE_CIRCLE_MERGED
    )
    entry.pop("isrc_id", None)
    _serve(responses, data)


def test_merged_mbid_is_the_current_recording(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """An entry whose MBID MusicBrainz merged into another recording is that one: its
    recording has the current MBID and is the track of its album (the album's tracks
    name only the current MBID)."""
    _stone_circle_episode(responses)
    job = start(client)
    run_nts()

    row = episode_tracks(session)[3]
    recording = session.get_one(Recording, row.recording_id)
    assert recording.mbid == uuid.UUID(STONE_CIRCLE)
    [track] = recording.tracks
    assert track.release_group.release_mbid == uuid.UUID(ALCHEMY)
    assert row.musicbrainz_lookup is MusicBrainzLookup.album
    log = [e["message"] for e in get_job(client, job["id"])["log"]]
    assert (
        f"3. Third Ear Band — Stone Circle: MusicBrainz recording {STONE_CIRCLE_MERGED} is "
        f"merged into {STONE_CIRCLE}" in log
    )


def test_reimport_follows_a_merged_mbid(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """The entry's loose recording an earlier import made with the merged MBID gets the
    current one and becomes the album's track when the episode is imported again."""
    _stone_circle_episode(responses)
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, _MergesUnknownMusicBrainz(), importers)
    recording_id = episode_tracks(session)[3].recording_id
    assert recording_id is not None
    assert session.get_one(Recording, recording_id).mbid == uuid.UUID(STONE_CIRCLE_MERGED)

    start(client, NTS_EPISODE)
    run_queued(session, job_queue, settings, MockMusicBrainz(), importers)
    session.expire_all()
    row = episode_tracks(session)[3]
    assert row.recording_id == recording_id
    recording = session.get_one(Recording, recording_id)
    assert recording.mbid == uuid.UUID(STONE_CIRCLE)
    [track] = recording.tracks
    assert track.release_group.release_mbid == uuid.UUID(ALCHEMY)


def test_reimport_merges_a_merged_mbid_into_the_library_recording(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """The entry's loose recording with the merged MBID, made by an earlier import
    beside the library's album that has the current recording, is merged into that
    one when the episode is imported again (the library had the song twice)."""
    _stone_circle_episode(responses)
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    musicbrainz = MockMusicBrainz()
    alchemy = import_release(session, musicbrainz.get_release(uuid.UUID(ALCHEMY)))
    [stone_circle] = [t.recording for t in alchemy.tracks if t.position == 4]
    start(client)
    run_queued(session, job_queue, settings, _MergesUnknownMusicBrainz(), importers)
    loose_id = episode_tracks(session)[3].recording_id
    assert loose_id is not None and loose_id != stone_circle.id

    start(client, NTS_EPISODE)
    run_queued(session, job_queue, settings, musicbrainz, importers)
    session.expire_all()
    row = episode_tracks(session)[3]
    assert row.recording_id == stone_circle.id
    assert row.musicbrainz_lookup is MusicBrainzLookup.in_library
    assert session.get(Recording, loose_id) is None


def _cucurrucucu_episode(responses: dict[str, httpx2.Response]) -> None:
    """The episode with Caetano Veloso's "Cucurrucucú Paloma" as its 3rd entry, by the
    MBID NTS gave it on the 3 Dec 2026 episode: a recording credited to Alberto
    Iglesias, only on a promo compilation."""
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(
        artist="Caetano Veloso",
        title="Cucurrucucú Paloma",
        musicbrainz_track_id=CUCURRUCUCU_IGLESIAS,
    )
    entry.pop("isrc_id", None)
    _serve(responses, data)


class _SearchFindsNothing(MockMusicBrainz):
    """MusicBrainz whose recording searches find nothing (as for an entry only the
    given MBID's recording is known for)."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/ws/2/recording":
            self.requests.append(request)
            return httpx2.Response(200, content=fixture("search_recording_empty"))
        return super()._handle(request)


def test_station_mbid_that_does_not_fit_the_text(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """An MBID NTS gives whose recording does not fit the station's text (another
    artist) is not the entry's when the search finds one that fits: the entry's
    recording has that one's MBID and is the track of its album."""
    _cucurrucucu_episode(responses)
    start(client)
    run_nts()

    row = episode_tracks(session)[3]
    recording = session.get_one(Recording, row.recording_id)
    assert recording.mbid == uuid.UUID(CUCURRUCUCU)
    [track] = recording.tracks
    assert track.release_group.release_mbid == uuid.UUID(HABLE_CON_ELLA)
    assert row.musicbrainz_lookup is MusicBrainzLookup.album
    assert "not the given MBID's recording Cucurrucucú paloma — Alberto Iglesias " in (
        row.musicbrainz_lookup_detail
    )
    assert (
        session.exec(
            select(Recording).where(Recording.mbid == uuid.UUID(CUCURRUCUCU_IGLESIAS))
        ).first()
        is None
    )


def test_reimport_replaces_a_station_mbid_that_does_not_fit(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """Without a search hit that fits, the MBID NTS gives is taken as before, the
    detail saying its recording does not fit; when the episode is imported again and
    the search finds the entry's recording, the entry's loose recording gets that
    one's MBID and becomes the track of its album."""
    _cucurrucucu_episode(responses)
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, _SearchFindsNothing(), importers)
    row = episode_tracks(session)[3]
    recording_id = row.recording_id
    assert recording_id is not None
    assert session.get_one(Recording, recording_id).mbid == uuid.UUID(CUCURRUCUCU_IGLESIAS)
    assert row.musicbrainz_lookup is MusicBrainzLookup.no_album
    assert "though the given MBID's recording" in row.musicbrainz_lookup_detail

    job = start(client, NTS_EPISODE)
    run_queued(session, job_queue, settings, MockMusicBrainz(), importers)
    session.expire_all()
    row = episode_tracks(session)[3]
    assert row.recording_id == recording_id
    recording = session.get_one(Recording, recording_id)
    assert recording.mbid == uuid.UUID(CUCURRUCUCU)
    [track] = recording.tracks
    assert track.release_group.release_mbid == uuid.UUID(HABLE_CON_ELLA)
    log = [e["message"] for e in get_job(client, job["id"])["log"]]
    assert (
        f"radio: recording {recording_id} ('Cucurrucucú Paloma') now has MusicBrainz "
        f"{CUCURRUCUCU}, not {CUCURRUCUCU_IGLESIAS}, which does not fit the station's text" in log
    )


class _SearchFindsMovement1(MockMusicBrainz):
    """MusicBrainz whose recording search's best hit is "Movement 1" of "Promises"."""

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        response = super()._handle(request)
        query = request.url.params.get("query", "").lower()
        if request.url.path == "/ws/2/recording" and "movement" in query:
            hits = json.loads(response.content)
            hits["recordings"][0]["id"] = MOVEMENT_1
            return httpx2.Response(200, content=json.dumps(hits).encode())
        return response


def test_album_in_the_library_without_cover_gets_it(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """The album of an entry found by search is in the library already, without a
    cover (imported as metadata only, or by an earlier import that could not fetch
    it): the entry's recording is its track already, and the album gets the cover
    the import fetched."""
    musicbrainz = _SearchFindsMovement1()
    promises = import_release(session, musicbrainz.get_release(uuid.UUID(PROMISES_RELEASE)))
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(artist="Floating Points", title="Movement 1", musicbrainz_track_id=None)
    entry.pop("isrc_id", None)
    _serve(responses, data)
    cover_url = f"https://coverartarchive.org/release/{PROMISES_RELEASE}/front-1200"
    responses[cover_url] = httpx2.Response(200, content=png_bytes())
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    start(client)
    run_queued(session, job_queue, settings, musicbrainz, importers)
    session.expire_all()
    movement = session.get_one(Recording, episode_tracks(session)[3].recording_id)
    assert movement.mbid == uuid.UUID(MOVEMENT_1)
    assert [track.release_group_id for track in movement.tracks] == [promises.id]
    assert promises.cover_uri is not None
    assert count(session, ReleaseGroup) == 3  # and The Route, Doris's EP


def test_library_album_of_a_known_recording_gets_its_cover(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    """The entry's recording (by MBID) is on a library album without a cover: it is not
    looked up again, but the album gets its Cover Art Archive cover."""
    musicbrainz = MockMusicBrainz()
    promises = import_release(session, musicbrainz.get_release(uuid.UUID(PROMISES_RELEASE)))
    assert promises.cover_uri is None
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(artist="Floating Points", title="Movement 1", musicbrainz_track_id=MOVEMENT_1)
    entry.pop("isrc_id", None)
    _serve(responses, data)
    cover_url = f"https://coverartarchive.org/release/{PROMISES_RELEASE}/front-1200"
    responses[cover_url] = httpx2.Response(200, content=png_bytes())
    importers: dict[ImportKind, Importer] = {
        ImportKind.nts: NtsImporter(ytdlp, nts_transport(responses=responses))
    }
    job = start(client)
    run_queued(session, job_queue, settings, musicbrainz, importers)
    session.expire_all()
    assert episode_tracks(session)[3].recording_id == promises.tracks[0].recording_id
    assert promises.cover_uri is not None
    assert count(session, ReleaseGroup) == 3  # and The Route, Doris's EP
    browsed = {r.url.params.get("recording") for r in musicbrainz.requests}
    assert MOVEMENT_1 not in browsed  # not looked up: on the library's album already
    [library_cover] = get_job(client, job["id"])["proposal"]["radio"]["library_covers"]
    assert library_cover["release_group_id"] == str(promises.id)


def test_album_cover_not_fetched_is_a_warning(
    client: TestClient,
    session: Session,
    run_nts: Any,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
) -> None:
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][2]
    entry.update(artist="Floating Points", title="Movement 1", musicbrainz_track_id=MOVEMENT_1)
    entry.pop("isrc_id", None)
    _serve(responses, data)
    cover_url = f"https://coverartarchive.org/release/{PROMISES_RELEASE}/front-1200"
    responses[cover_url] = httpx2.Response(503, content=b"busy")
    job = start(client)
    run_nts()
    [promises] = session.exec(
        select(ReleaseGroup).where(ReleaseGroup.mbid == uuid.UUID(PROMISES_RELEASE_GROUP))
    ).all()
    assert promises.cover_uri is None
    warnings = [e["message"] for e in get_job(client, job["id"])["log"] if e["level"] == "warning"]
    assert "cover of 'Promises' not used: it could not be fetched" in warnings


# Fingerprints (AcoustID, ``ep.importers.radio_albums``): the fake fingerprint of a
# window names it (``tests.mock_acoustid``). Entry 12 (42:49-45:35) as Area's "Green
# Lights", which no search finds, is fingerprinted at 42:49-44:49; entry 13 (egoseed,
# 45:41-48:39) at 45:41-47:41.
GREEN_LIGHTS_POSITION, EGOSEED_POSITION = 12, 13


def _fingerprinting(
    responses: dict[str, httpx2.Response],
    ytdlp: FakeYtDlp,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[ImportKind, Importer], MockAcoustId, list[list[str]]]:
    """The NTS importer with AcoustID's mock in front of NTS's, entry 12 as Area's
    "Green Lights", and the ``ffmpeg`` commands of the fingerprints made."""
    data = _episode_data()
    entry = data["embeds"]["tracklist"]["results"][GREEN_LIGHTS_POSITION - 1]
    entry.update(artist="Area", title="Green Lights")
    entry.pop("isrc_id", None)
    _serve(responses, data)
    mock = MockAcoustId(
        {
            "FP@2569.000+120.000": "lookup_area_green_light",
            "FP@2741.000+120.000": ("lookup_area_green_light"),
        },
        fallback=nts_transport(responses=responses),
    )
    cuts: list[list[str]] = []

    def fpcalc(cut: list[str], calc: list[str]) -> str:
        cuts.append(cut)
        return fake_fpcalc(cut, calc)

    monkeypatch.setattr(fingerprint, "run_pipeline", fpcalc)
    return {ImportKind.nts: NtsImporter(ytdlp, mock.transport)}, mock, cuts


def _windows_inside_slices(cuts: list[list[str]], session: Session, path: Path) -> None:
    """Every fingerprint is of the episode file, in the slice of an entry."""
    slices = [
        (row.source.start_ms, row.source.end_ms)
        for row in episode_tracks(session).values()
        if row.source is not None
        and row.source.start_ms is not None
        and row.source.end_ms is not None
    ]
    for cut in cuts:
        assert cut[cut.index("-i") + 1] == str(path)
        start = float(cut[cut.index("-ss") + 1]) * 1000
        end = start + float(cut[cut.index("-t") + 1]) * 1000
        assert any(s <= start and end <= e for s, e in slices), cut


def test_fingerprints_on_retry(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a key nothing is fingerprinted. With one, importing the episode again
    (how episodes imported before get them) fingerprints the entries without an album
    in the library's file, not downloaded again: "Green Lights" gets Area's album,
    egoseed's entry is not taken for Area's recording (another artist) and says so."""
    importers, mock, cuts = _fingerprinting(responses, ytdlp, monkeypatch)
    job = start(client)
    run_queued(session, job_queue, settings, importers=importers)
    assert cuts == [] and mock.lookups == []
    green_lights = episode_tracks(session)[GREEN_LIGHTS_POSITION]
    assert green_lights.musicbrainz_lookup is MusicBrainzLookup.no_hits

    settings.acoustid_api_key = "test-key"
    assert client.post(f"/api/imports/{job['id']}/retry").status_code == 200
    run_queued(session, job_queue, settings, importers=importers)
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review", job["log"]  # Limbo, as before
    assert ytdlp.downloads == [NTS_SOUNDCLOUD]
    session.expire_all()
    episode = session.exec(select(RadioEpisode)).one()
    file = session.get_one(Source, episode.source_id)
    _windows_inside_slices(cuts, session, local_path(file.uri or "", settings))
    assert {lookup["client"] for lookup in mock.lookups} == {"test-key"}

    tracks = episode_tracks(session)
    green_lights = tracks[GREEN_LIGHTS_POSITION]
    assert green_lights.musicbrainz_lookup is MusicBrainzLookup.album
    assert green_lights.musicbrainz_lookup_detail.startswith(
        "by fingerprint at 42:49-44:49, score 0.87: Green Light — Area"
    )
    recording = session.get_one(Recording, green_lights.recording_id)
    assert recording.mbid == uuid.UUID(AREA_GREEN_LIGHT)
    [track] = session.exec(select(Track).where(Track.recording_id == recording.id)).all()
    assert track.release_group.title == "Fragments of the Morning"

    egoseed = tracks[EGOSEED_POSITION]
    assert egoseed.musicbrainz_lookup is MusicBrainzLookup.fingerprint_mismatch
    assert f"Green Light — Area ({AREA_GREEN_LIGHT})" in egoseed.musicbrainz_lookup_detail
    assert session.get_one(Recording, egoseed.recording_id).mbid is None
    # The others not found: no match.
    assert "no match on AcoustID" in tracks[4].musicbrainz_lookup_detail


def test_fingerprints_download_the_episode_first(
    client: TestClient,
    session: Session,
    job_queue: InMemoryConnector,
    settings: Settings,
    ytdlp: FakeYtDlp,
    library: dict[str, Any],
    responses: dict[str, httpx2.Response],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first import fingerprints the episode as it is downloaded, while building: one
    download, the file then moved into the library as without fingerprints."""
    importers, _, cuts = _fingerprinting(responses, ytdlp, monkeypatch)
    settings.acoustid_api_key = "test-key"
    job = start(client)
    run_queued(session, job_queue, settings, importers=importers)
    job = get_job(client, job["id"])
    assert job["state"] == "needs_review", job["log"]
    assert ytdlp.downloads == [NTS_SOUNDCLOUD]
    assert cuts and all(f"/.downloads/{job['id']}/" in cut[cut.index("-i") + 1] for cut in cuts)
    episode = session.exec(select(RadioEpisode)).one()
    file = session.get_one(Source, episode.source_id)
    assert local_path(file.uri or "", settings).is_file()
    green_lights = episode_tracks(session)[GREEN_LIGHTS_POSITION]
    assert green_lights.musicbrainz_lookup is MusicBrainzLookup.album
