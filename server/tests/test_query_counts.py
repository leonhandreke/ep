"""List endpoints load related rows in a fixed number of queries, however long the list.

Each case builds a small and a larger library and counts the SELECTs of one request,
with an empty session (as a request's own session would be).
"""

import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from ep.jobs.queue import create_import
from ep.models import ImportKind, MatchCandidate, MatchCandidateReason, Source, SourceKind
from ep.repositories import uri_of
from ep.settings import Settings
from tests.helpers import (
    credit,
    file_uri,
    make_artist,
    make_release_group,
    make_track,
    post,
    radio_episode,
)


@contextmanager
def count_selects(session: Session) -> Generator[list[str]]:
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, parameters: Any, *args: Any) -> None:
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append(statement)

    session.expunge_all()
    connection = session.connection()
    event.listen(connection, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(connection, "before_cursor_execute", capture)


def build_library(client: TestClient, audio_file: Path, size: int) -> dict[str, str]:
    """An artist with an album of ``size`` tracks and ``size`` singles, each with its own
    artist credit (a duo, joined differently). Each recording is playable as a slice of a
    file downloaded from a link (two levels of parents) and has a second slice, and is
    also on a compilation by an artist of its own (where the artist appears); the last
    recording is also on every single."""
    nina, other = make_artist(client), make_artist(client, "Other")

    def duo(position: int) -> list[dict[str, Any]]:
        return credit(nina, other, join=f" & {position} ")

    album = make_release_group(client, nina, artist_credit=duo(0))
    link = post(client, "/api/sources", {"kind": "youtube", "uri": f"https://youtu.be/{size}"})
    file = post(
        client,
        "/api/sources",
        {"kind": "file", "uri": file_uri(client, audio_file), "parent_id": link["id"]},
    )
    singles, recording = [], {}
    for position in range(1, size + 1):
        recording = post(
            client, "/api/recordings", {"title": f"Song {position}", "artist_credit": duo(position)}
        )
        make_track(client, album, recording, position)
        host = make_artist(client, f"Host {position}")
        make_track(client, make_release_group(client, host, f"Compilation {position}"), recording)
        for _ in range(2):
            post(
                client,
                "/api/sources",
                {
                    "kind": "slice",
                    "parent_id": file["id"],
                    "start_ms": position * 100,
                    "recording_id": recording["id"],
                },
            )
        singles.append(
            make_release_group(
                client, nina, f"Single {position}", artist_credit=duo(position), type="single"
            )
        )
    for single in singles:
        make_track(client, single, recording)
    return {"artist": nina["id"], "release_group": album["id"], "recording": recording["id"]}


# Paged lists (``PageDep``) count their rows for ``X-Total-Count``: one statement more.
CASES: list[tuple[str, Callable[[dict[str, str]], str], int]] = [
    # release group, total, tracks + recordings + credits, credit names, sources + ancestors
    ("release_group_tracks", lambda ids: f"/api/release-groups/{ids['release_group']}/tracks", 5),
    # artist, total, release groups + credits, credit names
    ("artist_release_groups", lambda ids: f"/api/artists/{ids['artist']}/release-groups", 4),
    ("artist_appearances", lambda ids: f"/api/artists/{ids['artist']}/appearances", 4),
    # ... and sources + ancestors (playability), release groups of the recordings (covers)
    ("artist_recordings", lambda ids: f"/api/artists/{ids['artist']}/recordings", 6),
    # artist, its counts (one statement)
    ("artist_detail", lambda ids: f"/api/artists/{ids['artist']}", 2),
    # recording + credit + tracks + release groups + their credits, names for each
    # credit, sources + ancestors, release groups with a cover (its cover)
    ("recording_detail", lambda ids: f"/api/recordings/{ids['recording']}", 5),
    # release group + credit + names, tracks + recordings, sources + ancestors
    ("release_group_detail", lambda ids: f"/api/release-groups/{ids['release_group']}", 4),
    # recording, sources + ancestors (twice: the list, and what plays), the imports
    # that added them
    ("recording_sources", lambda ids: f"/api/recordings/{ids['recording']}/sources", 4),
    # threshold + normalised query, then per type: by name/title, as "artist title";
    # episode tracks that played hits (tracks of release group hits, episode tracks), release
    # groups of recording hits, track counts, artist counts (release groups, loose)
    ("search", lambda ids: "/api/search?q=nina%20song", 14),
]


def check_counts(
    client: TestClient,
    session: Session,
    libraries: list[dict[str, str]],
    cases: list[tuple[str, Callable[[dict[str, str]], str], int]],
) -> None:
    """Each case's request, on each library, makes the expected number of SELECTs (the
    libraries are built once for all cases: building them is what takes the time)."""
    wrong = []
    for name, path, expected in cases:
        for ids in libraries:
            with count_selects(session) as statements:
                response = client.get(path(ids))
            assert response.status_code == 200, response.text
            if len(statements) != expected:
                listing = "\n\n".join(statements)
                wrong.append(f"{name}: {len(statements)}, not {expected}\n{listing}")
    assert not wrong, "\n\n".join(wrong)


def test_list_endpoint_query_count(client: TestClient, session: Session, audio_dir: Path) -> None:
    libraries = [
        build_library(client, audio_dir / audio_file, size)
        for size, audio_file in ((1, "album.flac"), (5, "song.mp3"))
    ]
    # The files were added by an import (the sources list shows it).
    job = create_import(session, ImportKind.folder, "ep://audio/")
    for source in session.exec(select(Source).where(Source.kind == SourceKind.file)):
        source.meta = {"import_job_id": str(job.id)}
    session.commit()
    check_counts(client, session, libraries, CASES)


def test_import_lists_query_count(client: TestClient, session: Session, settings: Settings) -> None:
    """Statements per list, however many jobs (with proposals): the job list three (with
    its total and the queue order: queued jobs), the repositories two."""
    music = settings.repositories["music"].path
    counts = []
    for size in (1, 5):
        for n in range(size):
            job = create_import(session, ImportKind.folder, uri_of(music / f"{size}-{n}", settings))
            job.proposal = {"issues": [], "releases": []}
            job.repository = "music"
        session.commit()
        for list_path in ("/api/imports", "/api/repositories"):
            with count_selects(session) as statements:
                response = client.get(list_path)
            assert response.status_code == 200
            counts.append(len(statements))
    assert counts == [3, 2, 3, 2]


def build_notes(client: TestClient, size: int) -> dict[str, str]:
    """A target artist, and ``size`` artists, release groups and recordings (on the
    release groups) whose notes link to it (and to each other, without display text) and
    mention a word; all tagged with one tag."""
    target = make_artist(client, f"Target {size}")
    word, tag = f"word{size}", f"tag{size}"
    tag_id = ""
    for n in range(size):
        artist = make_artist(client, f"Artist {size} {n}")
        album = make_release_group(client, artist, f"Album {size} {n}")
        song = post(client, "/api/recordings", {"title": f"S {n}", "artist_credit": credit(artist)})
        make_track(client, album, song)
        for type, entity in ("artist", artist), ("release_group", album), ("recording", song):
            body = (
                f"{word}: [[artist:{target['id']}|T]] [[release_group:{album['id']}]]\n"
                f"and [[recording:{song['id']}]] [[artist:{target['id']}]]"
            )
            response = client.put(
                f"/api/notes/{type}/{entity['id']}", json={"body": body, "base_updated_at": None}
            )
            assert response.status_code == 200, response.text
            response = client.post(f"/api/entity-tags/{type}/{entity['id']}", json={"name": tag})
            tag_id = response.json()[0]["id"]
        last = song
    return {"target": target["id"], "word": word, "tag": tag_id, "recording": last["id"]}


NOTE_CASES: list[tuple[str, Callable[[dict[str, str]], str], int]] = [
    # target; links + notes; owners per type (3); their covers; other link targets
    # without display text, per type (2)
    ("backlinks", lambda ids: f"/api/backlinks/artist/{ids['target']}", 8),
    # entity; note; its links; link targets per type (3); covers
    ("note", lambda ids: f"/api/notes/recording/{ids['recording']}", 7),
    # total; notes; owners per type (3); covers (paged lists: one more for the total)
    ("note_search", lambda ids: f"/api/notes/search?q={ids['word']}", 6),
    ("tags", lambda ids: "/api/tags", 2),
    # everything with the tag: per type (5) a count and, if the page reaches it, the
    # rows (so at most 10); albums of recordings; track counts; artist counts (2)
    ("tag_search", lambda ids: f"/api/search?tag_id={ids['tag']}&include_radio_only=true", 12),
    # entity; tags with counts
    ("entity_tags", lambda ids: f"/api/entity-tags/artist/{ids['target']}", 2),
    # entity; note (none: no links); tags; backlinks (as above, less the entity);
    # radio appearances
    ("entity_details", lambda ids: f"/api/entity-details/artist/{ids['target']}", 11),
]


def test_note_and_tag_lists_query_count(client: TestClient, session: Session) -> None:
    check_counts(client, session, [build_notes(client, size) for size in (1, 5)], NOTE_CASES)


def build_playlist(
    client: TestClient, session: Session, audio_dir: Path, audio_file: str, size: int
) -> dict[str, str]:
    """A playlist of ``size`` album tracks (each with its own credit, playable from a
    file), ``size`` episode tracks matched to them and ``size`` unmatched ones (from
    ``size`` episodes, in ``size`` shows), and ``size`` recordings without an album."""
    nina = make_artist(client, f"Nina {size}")
    album = make_release_group(client, nina, f"Album {size}")
    file = post(client, "/api/sources", {"kind": "file", "uri": f"ep://audio/{audio_file}"})
    playlist = post(client, "/api/playlists", {"name": f"Playlist {size}"})
    items: list[dict[str, Any]] = []
    for n in range(size):
        artist = make_artist(client, f"Artist {size} {n}")
        song = post(client, "/api/recordings", {"title": f"S {n}", "artist_credit": credit(artist)})
        track = make_track(client, album, song, n + 1)
        post(
            client,
            "/api/sources",
            {"kind": "slice", "parent_id": file["id"], "start_ms": 0, "recording_id": song["id"]},
        )
        loose = post(client, "/api/recordings", {"title": f"L {n}", "artist_credit": credit(nina)})
        matched, unmatched = radio_episode(
            session,
            "ep://audio/album.flac",
            [("A", "B", uuid.UUID(song["id"]), 0, 1000), ("C", "D", None, 1000, None)],
            slug=f"{size}-{n}",
        )
        items += [
            {"track_id": track["id"]},
            {"recording_id": loose["id"]},
            {"episode_track_id": str(matched.id)},
            {"episode_track_id": str(unmatched.id)},
        ]
    for body in items:
        post(client, f"/api/playlists/{playlist['id']}/items", body)
    return {"playlist": playlist["id"], "recording": song["id"]}


PLAYLIST_CASES: list[tuple[str, Callable[[dict[str, str]], str], int]] = [
    # playlist; items + recordings + credits + tracks + release groups + credits +
    # episode tracks + slices + episodes + shows + matched recordings + credits; credit names
    # (3 paths); sources + ancestors; the recordings' albums (covers); the files of the
    # recordings on none (their covers)
    ("playlist", lambda ids: f"/api/playlists/{ids['playlist']}", 8),
    ("playlists", lambda ids: f"/api/playlists?recording_id={ids['recording']}", 1),
]


def test_playlist_query_count(client: TestClient, session: Session, audio_dir: Path) -> None:
    libraries = [
        build_playlist(client, session, audio_dir, audio_file, size)
        for size, audio_file in ((1, "song.mp3"), (5, "song.m4a"))
    ]
    check_counts(client, session, libraries, PLAYLIST_CASES)


def test_match_review_query_count(client: TestClient, session: Session) -> None:
    """The review queue: its total; entries + episodes + shows + recordings + credits;
    credit names; candidates; slices' sources + ancestors (playback)."""
    counts = []
    for size in (1, 5):
        artist = make_artist(client, f"Queue {size}")
        for n in range(size):
            song = post(
                client, "/api/recordings", {"title": f"Q {n}", "artist_credit": credit(artist)}
            )
            matched, unmatched = radio_episode(
                session,
                "ep://audio/album.flac",
                [("A", "B", uuid.UUID(song["id"]), 0, 1000), ("C", "D", None, 1000, None)],
                slug=f"queue-{size}-{n}",
            )
            for entry in (matched, unmatched):
                for rank in range(2):
                    session.add(
                        MatchCandidate(
                            episode_track_id=entry.id,
                            rank=rank,
                            recording_mbid=uuid.uuid4(),
                            title=f"T {rank}",
                            reason=MatchCandidateReason.ambiguous,
                        )
                    )
        session.commit()
        with count_selects(session) as statements:
            response = client.get("/api/match-review")
        assert response.status_code == 200
        counts.append(len(statements))
    assert counts == [5, 5]
