"""A small, fixed demo library for development and the app's screenshot harness.

    uv run python -m ep.seed --database-url postgresql+psycopg://ep:ep@localhost:5432/ep_demo \\
        --library-dir /tmp/ep-demo/library

Migrates the database to head, refuses to touch one that has any library data or
jobs, and refuses a library directory that is not empty or lies under ``~/Music``. It
writes generated audio (ffmpeg sine tones, must be on the ``PATH``) and flat-colour
covers into the library directory (the managed repository ``library``), and the
repositories ``downloads`` and ``incoming`` (watched) and ``rips`` (not watched) into
the watch directory (``--watch-dir``, default ``<library dir>/../watch``). Run the
server with ``EP_REPOSITORIES`` set to them (the command prints it). Do not run a worker
against it: the demo jobs are rows only, with nothing in the queue (a worker would re-run
the "running" one).

Every state the app draws is in it: artists with accented names, one known only from
radio; albums, an EP, a single and a compilation with covers; a multi-disc album; loose
tracks; a single-file album played by slices; tracks that are link-only, without a
source, or whose file is missing; a radio show with two episodes (exact and estimated
times; entries matched to an album track, to a loose track, radio-only and unmatched);
every audio format a client decodes (FLAC, MP3, AAC in M4A, Ogg Vorbis, an Ogg Opus
episode, a WebM/Opus YouTube download);
notes with links between artists, albums, tracks and episodes (one broken); tags; and
import jobs running, waiting, needing review (one a long radio tracklist with a few
uncertain entries), failed and done.

Deterministic: IDs are UUID 5 of fixed names, timestamps fixed (the audio files are
regenerated, so their bytes depend on the ffmpeg version).
"""

import argparse
import json
import subprocess
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, text
from sqlmodel import Session, select

from ep import covers
from ep.importers.proposal import (
    Answer,
    CandidateType,
    Choice,
    ExistingTarget,
    IncomingArtist,
    IncomingCreditPart,
    IncomingImage,
    IncomingMedium,
    IncomingRadio,
    IncomingRadioEpisode,
    IncomingRadioEpisodeTrack,
    IncomingRadioShow,
    IncomingRelease,
    IncomingTrack,
    Issue,
    IssueCandidate,
    IssueKind,
    LogEntry,
    LogLevel,
    Origin,
    Proposal,
    Subject,
    SubjectType,
    UrlCover,
)
from ep.matching.match import LIKELY_MATCH_SCORE
from ep.models import (
    Artist,
    ArtistCredit,
    ArtistCreditName,
    ArtistType,
    EntityTag,
    EntityType,
    ImportJob,
    ImportKind,
    JobStage,
    JobState,
    Note,
    Playlist,
    PlaylistItem,
    RadioEpisode,
    RadioEpisodeTrack,
    RadioShow,
    RadioStation,
    Recording,
    ReleaseGroup,
    ReleaseGroupType,
    RepositoryState,
    Source,
    SourceKind,
    Tag,
    Track,
)
from ep.notes.links import format_link
from ep.notes.store import save_note
from ep.probe import probe
from ep.repositories import Repository, uri_of
from ep.settings import Settings

SERVER_DIR = Path(__file__).resolve().parent.parent
NAMESPACE = uuid.UUID("5d0c3a1e-8a51-4c1e-9a43-6f1d2b7e0e11")
BASE_TIME = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
# Tables the seed fills; "empty" means all of these are.
TABLES = (
    "artist",
    "release_group",
    "recording",
    "source",
    "radio_show",
    "playlist",
    "note",
    "tag",
    "import_job",
    "repository_state",
)


def review_choices(best_score: float) -> list[Choice]:
    """An uncertain issue's choices as the importer orders them (``issue_choices``): the
    best candidate first if it is likely, else a new entity; skip last."""
    first = [Choice.pick_candidate, Choice.create_new]
    if best_score < LIKELY_MATCH_SCORE:
        first.reverse()
    return [*first, Choice.skip]


class SeedError(Exception):
    pass


def det(*parts: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, "/".join(parts))


def _ffmpeg(*args: str | Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


# Encoder options by extension (flac: ffmpeg's default). Every decoder path of a client:
# MP3, AAC in MP4, FLAC, Opus in Ogg (.opus) and WebM, Vorbis in Ogg (.ogg).
_ENCODERS = {
    ".mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    ".m4a": ["-c:a", "aac"],
    ".opus": ["-c:a", "libopus", "-b:a", "64k"],
    ".webm": ["-c:a", "libopus", "-b:a", "64k"],
    ".ogg": ["-c:a", "vorbis", "-strict", "experimental", "-ac", "2"],
}


def tone(path: Path, seconds: float, frequency: int) -> Path:
    """A sine tone; the codec follows the extension (``_ENCODERS``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={frequency}:duration={seconds}:sample_rate=44100",
        *_ENCODERS.get(path.suffix, []),
        "-map_metadata",
        "-1",
        "-fflags",
        "+bitexact",
        path,
    )
    return path


def colour_png(colour: str) -> bytes:
    """A 300 x 300 PNG of one colour (``#rrggbb``)."""
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x{colour.lstrip('#')}:s=300x300",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-c:v",
            "png",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return result.stdout


class Seeder:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.library = settings.library_dir
        self.artists: dict[str, Artist] = {}
        self.recordings: dict[str, Recording] = {}
        self.release_groups: dict[str, ReleaseGroup] = {}
        self.credits: dict[str, ArtistCredit] = {}
        self.frequency = 220

    # Catalogue

    def artist(
        self,
        name: str,
        sort_name: str | None = None,
        disambiguation: str = "",
        type: ArtistType | None = None,
    ) -> Artist:
        key = f"{name}|{disambiguation}"
        artist = Artist(
            id=det("artist", key),
            name=name,
            sort_name=sort_name or name,
            disambiguation=disambiguation,
            type=type,
        )
        self.session.add(artist)
        self.artists[key] = artist
        return artist

    def credit(self, *parts: tuple[Artist, str]) -> ArtistCredit:
        """A credit of (artist, join phrase) parts."""
        name = "".join(artist.name + join for artist, join in parts)
        if name in self.credits:
            return self.credits[name]
        credit = ArtistCredit(id=det("credit", name), name=name)
        credit.names = [
            ArtistCreditName(
                id=det("credit", name, str(position)),
                artist_credit_id=credit.id,
                artist_id=artist.id,
                position=position,
                credited_name=artist.name,
                join_phrase=join,
            )
            for position, (artist, join) in enumerate(parts)
        ]
        self.session.add(credit)
        self.credits[name] = credit
        return credit

    def release_group(
        self,
        title: str,
        credit: ArtistCredit,
        type: ReleaseGroupType,
        date: str,
        colour: str | None,
    ) -> ReleaseGroup:
        release_group = ReleaseGroup(
            id=det("release_group", title),
            title=title,
            artist_credit_id=credit.id,
            type=type,
            date=date,
        )
        if colour is not None:
            covers.set_release_group_cover(release_group, colour_png(colour), self.settings)
        self.session.add(release_group)
        self.release_groups[title] = release_group
        return release_group

    def recording(self, title: str, credit: ArtistCredit, length_ms: int = 4000) -> Recording:
        recording = Recording(
            id=det("recording", title), title=title, artist_credit_id=credit.id, length_ms=length_ms
        )
        self.session.add(recording)
        # Before its sources: recording and source refer to each other, so the unit of
        # work cannot order their inserts by itself.
        self.session.flush()
        self.recordings[title] = recording
        return recording

    def track(
        self, release_group: ReleaseGroup, recording: Recording, position: int, disc: int = 1
    ) -> Track:
        track = Track(
            id=det("track", release_group.title, str(disc), str(position)),
            release_group_id=release_group.id,
            recording_id=recording.id,
            disc=disc,
            position=position,
        )
        self.session.add(track)
        return track

    def file(
        self,
        path: Path,
        seconds: float,
        recording: Recording | None = None,
        parent: Source | None = None,
        write: bool = True,
    ) -> Source:
        """A file source (generated unless ``write`` is false: a missing file, FLAC). Its
        facts are read from the file, as an import would."""
        self.frequency += 55
        if write:
            facts = probe(tone(path, seconds, self.frequency)).audio_facts()
        else:
            facts = {
                "media_type": "audio/flac",
                "codec": "flac",
                "duration_ms": round(seconds * 1000),
            }
        source = Source(
            id=det("source", str(path.relative_to(self.library.parent))),
            kind=SourceKind.file,
            uri=uri_of(path, self.settings),
            recording_id=recording.id if recording else None,
            parent_id=parent.id if parent else None,
            managed=path.is_relative_to(self.library),
        )
        for name, value in facts.items():
            setattr(source, name, value)
        self.session.add(source)
        return source

    def link(self, kind: SourceKind, uri: str, recording: Recording | None = None) -> Source:
        source = Source(
            id=det("source", uri),
            kind=kind,
            uri=uri,
            recording_id=recording.id if recording else None,
        )
        self.session.add(source)
        return source

    def slice(
        self, parent: Source, start_ms: int, end_ms: int | None, recording: Recording | None
    ) -> Source:
        source = Source(
            id=det("slice", str(parent.id), str(start_ms)),
            kind=SourceKind.slice,
            parent_id=parent.id,
            start_ms=start_ms,
            end_ms=end_ms,
            recording_id=recording.id if recording else None,
            duration_ms=(end_ms - start_ms) if end_ms else None,
        )
        self.session.add(source)
        return source

    def album_files(
        self, artist: str, release_group: ReleaseGroup, ext: str, *recordings: Recording
    ) -> None:
        folder = self.library / artist / release_group.title
        for number, recording in enumerate(recordings, 1):
            self.file(folder / f"{number:02d} {recording.title}{ext}", 4, recording)

    # Library

    def catalogue(self) -> None:
        bjork = self.artist("Björk", type=ArtistType.person)
        arca = self.artist("Arca", disambiguation="Venezuelan producer", type=ArtistType.person)
        self.artist("Arca", disambiguation="Italian band", type=ArtistType.group)
        sigur = self.artist("Sigur Rós", type=ArtistType.group)
        mark_bell = self.artist("Mark Bell", "Bell, Mark", type=ArtistType.person)
        fennesz = self.artist("Fennesz", type=ArtistType.person)
        glenn = self.artist("Beverly Glenn-Copeland", "Glenn-Copeland, Beverly")
        halo = self.artist("Laurel Halo", "Halo, Laurel", type=ArtistType.person)
        self.artist("Mùm", type=ArtistType.group)  # credited on nothing
        b, a, s, f = (
            self.credit((bjork, "")),
            self.credit((arca, "")),
            self.credit((sigur, "")),
            self.credit((fennesz, "")),
        )
        featuring = self.credit((bjork, " feat. "), (mark_bell, ""))
        self.session.flush()

        # An album in every state: own file, file missing, link only, no source.
        homogenic = self.release_group(
            "Homogenic", b, ReleaseGroupType.album, "1997-09-22", "#6d7f99"
        )
        hunter, joga, unravel, bachelorette, full = (
            self.recording(title, b, length)
            for title, length in [
                ("Hunter", 4000),
                ("Jóga", 4000),
                ("Unravel", 4000),
                ("Bachelorette", 4000),
                ("All Is Full of Love", 4000),
            ]
        )
        for position, recording in enumerate([hunter, joga, unravel, bachelorette, full], 1):
            self.track(homogenic, recording, position)
        folder = self.library / "Björk" / "Homogenic"
        bandcamp = self.link(SourceKind.bandcamp, "https://bjork.bandcamp.com/track/hunter")
        self.file(folder / "01 Hunter.flac", 4, hunter, parent=bandcamp)
        self.file(folder / "02 Jóga.flac", 4, joga)
        self.file(folder / "03 Unravel.flac", 4, unravel, write=False)  # missing on disk
        self.link(
            SourceKind.bandcamp, "https://bjork.bandcamp.com/track/bachelorette", bachelorette
        )
        self.link(SourceKind.youtube, "https://www.youtube.com/watch?v=GSWtPDAN3PE", joga)

        # A single of a track on the album (the same recording).
        single = self.release_group("Jóga", b, ReleaseGroupType.single, "1997-09-15", "#a3b18a")
        self.track(single, joga, 1)

        # Two discs, a track credited differently from the album.
        vespertine = self.release_group(
            "Vespertine", b, ReleaseGroupType.album, "2001-08-27", "#d8d2c4"
        )
        hidden, cocoon, pagan, aurora = (
            self.recording("Hidden Place", b),
            self.recording("Cocoon", b),
            self.recording("Pagan Poetry", b),
            self.recording("Aurora", featuring),
        )
        self.track(vespertine, hidden, 1)
        self.track(vespertine, cocoon, 2)
        self.track(vespertine, pagan, 1, disc=2)
        self.track(vespertine, aurora, 2, disc=2)
        folder = self.library / "Björk" / "Vespertine"
        # Cocoon has no file: it plays only as a radio excerpt ("Strings only").
        for name, recording in [
            ("1-01 Hidden Place.m4a", hidden),
            ("2-01 Pagan Poetry.m4a", pagan),
            ("2-02 Aurora.m4a", aurora),
        ]:
            self.file(folder / name, 4, recording)

        # A single-file album: one file, a slice per track.
        medulla = self.release_group("Medúlla", b, ReleaseGroupType.album, "2004-08-30", "#3f3a36")
        whole = self.file(self.library / "Björk" / "Medúlla" / "Medúlla.flac", 12)
        for position, title in enumerate(
            ["Pleasure Is All Mine", "Show Me Forgiveness", "Where Is the Line"], 1
        ):
            recording = self.recording(title, b)
            self.track(medulla, recording, position)
            start = (position - 1) * 4000
            self.slice(whole, start, start + 4000 if position < 3 else None, recording)

        # Loose tracks: one downloaded from YouTube (WebM/Opus, what yt-dlp keeps), one
        # only a link.
        loose = self.recording("Loose Tone", b)
        youtube = self.link(SourceKind.youtube, "https://www.youtube.com/watch?v=-i8dwSGgZjE")
        self.file(self.library / "Björk" / "Loose Tone.webm", 4, loose, parent=youtube)
        demo = self.recording("Demo 1993", b)
        self.link(SourceKind.soundcloud, "https://soundcloud.com/bjork/demo-1993", demo)

        # An EP, a compilation.
        ep = self.release_group("&&&&&", a, ReleaseGroupType.ep, "2013-07-01", "#c46a9b")
        piel = self.recording("Piel", a)
        self.track(ep, piel, 1)
        self.album_files("Arca", ep, ".mp3", piel)
        agaetis = self.release_group(
            "Ágætis byrjun", s, ReleaseGroupType.album, "1999-06-12", "#b7c9d6"
        )
        svefn = self.recording("Svefn-g-englar", s)
        self.track(agaetis, svefn, 1)
        self.album_files("Sigur Rós", agaetis, ".ogg", svefn)  # Ogg Vorbis
        heim = self.release_group(
            "Hvarf/Heim", s, ReleaseGroupType.compilation, "2007-11-05", "#7a8b6f"
        )
        self.track(heim, svefn, 1)

        # An album with nothing to play: links and metadata only.
        agora = self.release_group("Agora", f, ReleaseGroupType.album, "2019-03-29", "#2d4a5a")
        for position, title in enumerate(["In My Room", "Rainfall", "Agora", "We Trigger"], 1):
            recording = self.recording(title, f, 6000)
            self.track(agora, recording, position)
            if position < 4:
                self.link(
                    SourceKind.spotify, f"https://open.spotify.com/track/agora{position}", recording
                )

        self.glenn, self.halo = glenn, halo
        self.session.flush()

    def radio(self) -> None:
        show = RadioShow(
            id=det("radio_show", "late-night-tapes"),
            station=RadioStation.nts,
            slug="late-night-tapes",
            name="Late Night Tapes",
            description="Two hours of records for the night shift.",
        )
        show.image_uri = str(
            covers.write_image("radio-show", show.id, colour_png("#1f2a44"), self.settings)
        )
        self.session.add(show)
        ever_new = self.recording("Ever New", self.credit((self.glenn, "")))
        hour_logic = self.recording("Hour Logic", self.credit((self.halo, "")))
        episodes = [
            (
                "homage-to-the-night-shift",
                "Homage to the night shift",
                datetime(2025, 3, 14, 22, tzinfo=UTC),
                "London",
                60,
                ".opus",  # Ogg Opus, as downloaded from SoundCloud
                False,
                [
                    ("Björk", "Jóga", self.recordings["Jóga"], 5000, 15000),
                    ("Björk", "Loose Tone", self.recordings["Loose Tone"], 15000, 25000),
                    ("Beverly Glenn-Copeland", "Ever New", ever_new, 25000, 35000),
                    ("Laurel Halo", "Hour Logic", hour_logic, 35000, 45000),
                    ("Unknown Artist", "Untitled", None, 45000, None),
                ],
            ),
            (
                "strings-only",
                "Strings only",
                datetime(2024, 11, 24, 22, tzinfo=UTC),
                None,
                40,
                ".m4a",
                True,
                [
                    ("Björk", "Cocoon", self.recordings["Cocoon"], 5000, 15000),
                    ("Beverly Glenn-Copeland", "Ever New", ever_new, 20000, 30000),
                ],
            ),
        ]
        for slug, name, broadcast_at, location, seconds, extension, estimated, entries in episodes:
            page = self.link(
                SourceKind.nts, f"https://www.nts.live/shows/late-night-tapes/episodes/{slug}"
            )
            path = (
                self.library
                / "_radio"
                / "NTS"
                / "Late Night Tapes"
                / f"{broadcast_at:%Y-%m-%d} {name}{extension}"
            )
            file = self.file(path, seconds, parent=page)
            episode = RadioEpisode(
                id=det("radio_episode", slug),
                show_id=show.id,
                slug=slug,
                name=name,
                description=f"{name}: a demo episode.",
                broadcast_at=broadcast_at,
                location=location,
                url=page.uri or "",
                source_id=file.id,
            )
            episode.image_uri = str(
                covers.write_image(
                    "radio-episode", episode.id, colour_png("#44385c"), self.settings
                )
            )
            self.session.add(episode)
            for position, (artist_text, title_text, recording, start, end) in enumerate(entries, 1):
                piece = self.slice(file, start, end, recording)
                self.session.add(
                    RadioEpisodeTrack(
                        id=det("radio_episode_track", slug, str(position)),
                        episode_id=episode.id,
                        position=position,
                        artist_text=artist_text,
                        title_text=title_text,
                        recording_id=recording.id if recording else None,
                        source_id=piece.id,
                        offset_is_estimate=estimated,
                    )
                )
        self.show = show
        self.session.flush()

    def playlists(self) -> None:
        """A playlist of an album track, a radio episode track (of a radio-only recording)
        and a
        loose track."""
        playlist = Playlist(id=det("playlist", "night"), name="Night drive")
        self.session.add(playlist)
        jóga, loose = self.recordings["Jóga"].id, self.recordings["Loose Tone"].id
        episode_track = det("radio_episode_track", "homage-to-the-night-shift", "3")
        items = [  # (recording, track, episode track)
            (jóga, det("track", "Homogenic", "1", "2"), None),
            (None, None, episode_track),
            (loose, None, None),
        ]
        self.session.flush()
        for position, (recording_id, track_id, episode_track_id) in enumerate(items):
            self.session.add(
                PlaylistItem(
                    id=det("playlist_item", "night", str(position)),
                    playlist_id=playlist.id,
                    position=position,
                    recording_id=recording_id,
                    track_id=track_id,
                    episode_track_id=episode_track_id,
                )
            )
        self.session.flush()

    # Notes and tags

    def notes_and_tags(self) -> None:
        def link(type: EntityType, entity: Artist | ReleaseGroup | Recording | RadioEpisode) -> str:
            title = entity.title if isinstance(entity, (ReleaseGroup, Recording)) else entity.name
            return format_link(type, entity.id, title)

        bjork = self.artists["Björk|"]
        mark_bell = self.artists["Mark Bell|"]
        homogenic, vespertine = self.release_groups["Homogenic"], self.release_groups["Vespertine"]
        joga = self.recordings["Jóga"]
        night = self.session.get_one(
            RadioEpisode, det("radio_episode", "homage-to-the-night-shift")
        )
        broken = format_link(EntityType.artist, det("artist", "The Sugarcubes"), "The Sugarcubes")
        notes = [
            (
                EntityType.artist,
                bjork.id,
                "# Björk\n\n"
                f"Start with {link(EntityType.release_group, homogenic)}, then go sideways to "
                f"{link(EntityType.release_group, vespertine)} for the quiet version of the "
                "same idea.\n\n"
                f"- Collaborators worth following: {link(EntityType.artist, mark_bell)}\n"
                f"- Before all this: {broken} — artist was merged, relink\n"
                f"- Heard on {link(EntityType.radio_episode, night)}\n\n"
                "> Every record sounds like a different room.\n",
            ),
            (
                EntityType.release_group,
                homogenic.id,
                f"Strings and beats. {link(EntityType.recording, joga)} is the centre of it; "
                f"produced with {link(EntityType.artist, mark_bell)}.\n",
            ),
            (
                EntityType.recording,
                joga.id,
                f"Played on {link(EntityType.radio_episode, night)}, talked over at the start.\n",
            ),
            (
                EntityType.artist,
                mark_bell.id,
                f"# Mark Bell\n\nProducer, half of LFO.\n\n### Where he shows up\n\n"
                f"- Co-producer on {link(EntityType.release_group, homogenic)}\n",
            ),
            (
                EntityType.radio_episode,
                night.id,
                f"Into {link(EntityType.artist, self.halo)} near the end.\n",
            ),
        ]
        for entity_type, entity_id, body in notes:
            self.session.add(
                Note(
                    id=det("note", entity_type, str(entity_id)),
                    entity_type=entity_type,
                    entity_id=entity_id,
                    body=body,
                )
            )
            self.session.flush()
            save_note(self.session, entity_type, entity_id, body)
        tags = {
            "strings": [
                (EntityType.release_group, homogenic.id),
                (EntityType.recording, joga.id),
                (EntityType.release_group, vespertine.id),
            ],
            "string-quartet": [(EntityType.recording, self.recordings["Cocoon"].id)],
            "icelandic": [
                (EntityType.artist, bjork.id),
                (EntityType.artist, self.artists["Sigur Rós|"].id),
            ],
            "late night": [
                (EntityType.radio_episode, night.id),
                (EntityType.radio_show, self.show.id),
            ],
        }
        for name, entities in tags.items():
            tag = Tag(id=det("tag", name), name=name)
            self.session.add(tag)
            for entity_type, entity_id in entities:
                self.session.add(
                    EntityTag(
                        id=det("entity_tag", name, str(entity_id)),
                        tag_id=tag.id,
                        entity_type=entity_type,
                        entity_id=entity_id,
                    )
                )
        self.session.flush()

    # Operations

    def repositories(self) -> None:
        """The repositories' directories, and the watched ones' state."""
        for name, repository in self.settings.repositories.items():
            repository.path.mkdir(parents=True, exist_ok=True)
            if repository.watched:
                self.session.add(
                    RepositoryState(
                        id=det("repository_state", name), name=name, baseline_at=BASE_TIME
                    )
                )
        self.session.flush()

    def folder(self, repository: str, name: str) -> str:
        """The URI of a folder in a repository (made, empty)."""
        path = self.settings.repositories[repository].path / name
        path.mkdir(parents=True, exist_ok=True)
        return uri_of(path, self.settings)

    def jobs(self) -> None:
        now = BASE_TIME + timedelta(days=13, hours=10)

        def log(minutes: float, *messages: str) -> list[dict]:
            return [
                LogEntry(
                    at=now + timedelta(minutes=minutes, seconds=index),
                    level=LogLevel.info,
                    message=m,
                ).model_dump(mode="json")
                for index, m in enumerate(messages)
            ]

        def job(name: str, kind: ImportKind, input: str, minutes: float, **fields: Any) -> None:
            created = now + timedelta(minutes=minutes)
            row = ImportJob(id=det("import_job", name), kind=kind, input=input, **fields)
            row.created_at = row.updated_at = created
            self.session.add(row)

        def credit(name: str) -> list[IncomingCreditPart]:
            return [IncomingCreditPart(artist_key=name, credited_name=name)]

        # Done: a folder (one new artist), a Bandcamp album.
        job(
            "treasure",
            ImportKind.folder,
            self.folder("downloads", "Cocteau Twins - Treasure"),
            -24 * 60,
            state=JobState.done,
            repository="downloads",
            created={"artist": 1, "release_group": 1, "recording": 10, "track": 10, "source": 10},
            proposal=Proposal(
                artists=[IncomingArtist(key="Cocteau Twins", name="Cocteau Twins")],
                releases=[
                    IncomingRelease(
                        key="treasure", title="Treasure", credit=credit("Cocteau Twins"), tracks=[]
                    )
                ],
            ).model_dump(mode="json"),
            log=log(-24 * 60, "started", "done, created: artist 1, recording 10, track 10"),
        )
        job(
            "untrue",
            ImportKind.bandcamp,
            "https://burial.bandcamp.com/album/untrue",
            -23 * 60,
            state=JobState.done,
            created={"release_group": 1, "recording": 13, "track": 13, "source": 26},
            proposal=Proposal(
                releases=[
                    IncomingRelease(
                        key="untrue", title="Untrue", credit=credit("Burial"), tracks=[]
                    )
                ]
            ).model_dump(mode="json"),
            log=log(-23 * 60, "started", "done, created: recording 13, track 13, source 26"),
        )
        # Failed: an error (retry or dismiss).
        job(
            "shade",
            ImportKind.folder,
            self.folder("downloads", "Grouper - Shade"),
            -100,
            state=JobState.failed,
            repository="downloads",
            error="the folder has no audio files EP can read",
            log=log(-100, "started", "the folder has no audio files EP can read"),
        )
        # Applied in part: two playlist entries failed to download (retry 2).
        playlist_tracks = [
            IncomingTrack(
                key=f"https://www.youtube.com/watch?v=entry{n}",
                medium_key=f"https://www.youtube.com/watch?v=entry{n}",
                position=n,
                title=f"Neighborhood {n}",
                credit=credit("The Dwarfs"),
            )
            for n in range(1, 10)
        ]
        failures = [
            Issue(
                id=f"download_failed:{track.medium_key}",
                kind=IssueKind.download_failed,
                message="download failed: Video unavailable",
                subject=Subject(
                    type=SubjectType.medium, key=track.medium_key or "", label=track.title
                ),
                choices=[Choice.retry, Choice.skip],
                blocking=False,
            )
            for track in playlist_tracks[7:]
        ]
        job(
            "playlist",
            ImportKind.youtube,
            "https://www.youtube.com/playlist?list=PLdemoNeighborhoods",
            -170,
            state=JobState.needs_review,
            created={"release_group": 1, "recording": 7, "track": 7, "source": 14},
            proposal=Proposal(
                media=[
                    IncomingMedium(
                        key=track.medium_key or "",
                        path=None,
                        download=True,
                        managed=True,
                        origin=Origin(kind=SourceKind.youtube, uri=track.medium_key or ""),
                    )
                    for track in playlist_tracks[7:]
                ],
                artists=[IncomingArtist(key="The Dwarfs", name="The Dwarfs")],
                releases=[
                    IncomingRelease(
                        key="playlist",
                        title="Neighborhoods",
                        credit=credit("The Dwarfs"),
                        tracks=playlist_tracks,
                    )
                ],
                issues=failures,
            ).model_dump(mode="json"),
            log=log(
                -170,
                "started",
                "download failed: Video unavailable (2 of 9)",
                "applied; needs review: 2 open issue(s) left out for now",
            ),
        )
        # Needs review: another edition of an album in the library.
        agaetis = self.release_groups["Ágætis byrjun"]
        job(
            "agaetis",
            ImportKind.folder,
            self.folder("incoming", "Sigur Rós - Ágætis byrjun (2019)"),
            -60,
            state=JobState.needs_review,
            repository="incoming",
            proposal=Proposal(
                artists=[
                    IncomingArtist(
                        key="Sigur Rós",
                        name="Sigur Rós",
                        target=ExistingTarget(id=self.artists["Sigur Rós|"].id, label="Sigur Rós"),
                    )
                ],
                releases=[
                    IncomingRelease(
                        key="agaetis", title="Ágætis byrjun", credit=credit("Sigur Rós"), tracks=[]
                    )
                ],
                issues=[
                    Issue(
                        id="release_conflict:agaetis",
                        kind=IssueKind.release_conflict,
                        message=(
                            "'Ágætis byrjun — Sigur Rós' is already in the library from "
                            "another MusicBrainz release."
                        ),
                        subject=Subject(
                            type=SubjectType.release,
                            key="agaetis",
                            label="Ágætis byrjun — Sigur Rós",
                        ),
                        candidates=[
                            IssueCandidate(
                                type=CandidateType.release_group,
                                id=agaetis.id,
                                title=agaetis.title,
                                subtitle="Sigur Rós",
                                detail=agaetis.date,
                                score=100,
                            )
                        ],
                        choices=[Choice.pick_candidate, Choice.skip],
                    )
                ],
            ).model_dump(mode="json"),
            log=log(-60, "started", "needs review: 1 open issue(s)"),
        )
        # Needs review: a radio episode with uncertain entries (several kinds).
        self._radio_review(job, log)
        # Needs review: a long radio tracklist, few entries uncertain.
        self._long_radio_review(job, log)
        # Running (downloading 3 of 5), and one waiting behind it.
        job(
            "agora",
            ImportKind.bandcamp,
            "https://fennesz.bandcamp.com/album/agora-live",
            -1,
            state=JobState.running,
            stage=JobStage.download,
            progress_done=2,
            progress_total=5,
            progress_item=0.62,
            proposal=Proposal(
                releases=[
                    IncomingRelease(
                        key="agora-live",
                        title="Agora (Live)",
                        credit=credit("Fennesz"),
                        cover=UrlCover(url="https://f4.bcbits.com/img/a0000000000_10.jpg"),
                        tracks=[],
                    )
                ]
            ).model_dump(mode="json"),
            log=log(
                -1,
                "started",
                "matched release group “Agora” (MusicBrainz)",
                "artist Fennesz → existing artist (score 0.99)",
                "downloading 03 “We Trigger the Sun” (FLAC)",
            ),
        )
        job(
            "bunny",
            ImportKind.folder,
            self.folder("downloads", "Arthur Russell - Picture of Bunny Rabbit"),
            0,
            state=JobState.queued,
            repository="downloads",
        )
        self.session.flush()

    @staticmethod
    def _radio_tracks(url: str, entries: list[tuple[str, str, int, bool]]) -> list[IncomingTrack]:
        """Loose tracks for tracklist entries (artist, title, start, estimated)."""
        return [
            IncomingTrack(
                key=f"{url}#{n}",
                medium_key=url,
                start_ms=start,
                position=n,
                title=title,
                credit=[IncomingCreditPart(artist_key=artist, credited_name=artist)],
                optional=True,
            )
            for n, (artist, title, start, _) in enumerate(entries, 1)
        ]

    @staticmethod
    def _radio_proposal(
        show: IncomingRadioShow,
        episode: IncomingRadioEpisode,
        entries: list[tuple[str, str, int, bool]],
        tracks: list[IncomingTrack],
        issues: list[Issue],
    ) -> Proposal:
        url = episode.url
        return Proposal(
            media=[
                IncomingMedium(
                    key=url,
                    path=None,
                    managed=True,
                    download=True,
                    origin=Origin(kind=SourceKind.nts, uri=url),
                )
            ],
            artists=[
                IncomingArtist(key=artist, name=artist)
                for artist in dict.fromkeys(e[0] for e in entries)
            ],
            loose_tracks=tracks,
            radio=IncomingRadio(
                show=show,
                episode=episode,
                medium_key=url,
                entries=[
                    IncomingRadioEpisodeTrack(
                        position=n,
                        track_key=track.key,
                        artist_text=track.credit[0].credited_name,
                        title_text=track.title,
                        start_ms=track.start_ms,
                        offset_is_estimate=estimated,
                    )
                    for n, (track, (*_, estimated)) in enumerate(
                        zip(tracks, entries, strict=True), 1
                    )
                ],
            ),
            issues=issues,
        )

    @staticmethod
    def _track_subject(track: IncomingTrack) -> Subject:
        label = f"{track.credit[0].credited_name} — {track.title}"
        return Subject(type=SubjectType.track, key=track.key, label=label)

    def _radio_review(self, job: Callable[..., None], log: Callable[..., list[dict]]) -> None:
        url = "https://www.nts.live/shows/late-night-tapes/episodes/turiya-and-friends"
        entries = [
            ("Alice Coltrane", "Turiya and Ramakrishna", 602000, False),
            ("Laurel Halo", "Unknown title", 1095000, False),
            ("Arca", "Piel", 1990000, False),
            ("Jon Hassell", "Dreamworld", 3520000, True),
        ]
        tracks = self._radio_tracks(url, entries)
        joga = self.recordings["Jóga"]
        arcas = [a for key, a in self.artists.items() if key.startswith("Arca|")]
        subject = self._track_subject

        issues = [
            Issue(
                id=f"uncertain_recording:{tracks[0].key}",
                kind=IssueKind.uncertain_recording,
                message="Is 'Turiya and Ramakrishna' one of these recordings, or new?",
                subject=subject(tracks[0]),
                candidates=[
                    IssueCandidate(
                        type=CandidateType.recording,
                        id=joga.id,
                        title=joga.title,
                        subtitle="Björk",
                        detail="0:04",
                        score=88,
                    )
                ],
                choices=review_choices(88),
                blocking=False,
            ),
            Issue(
                id=f"metadata_not_found:{tracks[1].key}",
                kind=IssueKind.metadata_not_found,
                message="The station gave no title for this track.",
                subject=subject(tracks[1]),
                choices=[Choice.keep_as_entered, Choice.skip],
                blocking=False,
            ),
            Issue(
                id="uncertain_artist:Arca",
                kind=IssueKind.uncertain_artist,
                message="Is 'Arca' one of these artists in the library, or new?",
                subject=Subject(type=SubjectType.artist, key="Arca", label="Arca"),
                candidates=[
                    IssueCandidate(
                        type=CandidateType.artist,
                        id=artist.id,
                        title=artist.name,
                        subtitle=artist.disambiguation,
                        score=score,
                    )
                    # Homonyms: both have the name exactly.
                    for artist, score in zip(arcas, (100, 100), strict=True)
                ],
                choices=review_choices(100),
                blocking=False,
            ),
            Issue(
                id=f"uncertain_recording:{tracks[3].key}",
                kind=IssueKind.uncertain_recording,
                message="Is 'Dreamworld' one of these recordings in the library, or new?",
                subject=subject(tracks[3]),
                candidates=[
                    IssueCandidate(
                        type=CandidateType.recording,
                        id=self.recordings["Cocoon"].id,
                        title="Cocoon",
                        subtitle="Björk",
                        score=67,
                    )
                ],
                choices=review_choices(67),
                answer=Answer(choice=Choice.create_new),
                blocking=False,
            ),
        ]
        proposal = self._radio_proposal(
            IncomingRadioShow(
                station=RadioStation.nts, slug="late-night-tapes", name="Late Night Tapes"
            ),
            IncomingRadioEpisode(
                slug="turiya-and-friends",
                name="Turiya and friends",
                broadcast_at=datetime(2025, 3, 21, 22, tzinfo=UTC),
                url=url,
                image=IncomingImage(url="https://media.ntslive.co.uk/demo.jpg"),
            ),
            entries,
            tracks,
            issues,
        )
        job(
            "turiya",
            ImportKind.nts,
            url,
            -90,
            state=JobState.needs_review,
            proposal=proposal.model_dump(mode="json"),
            log=log(-90, "started", "needs review: 3 open issue(s)"),
        )

    def _long_radio_review(self, job: Callable[..., None], log: Callable[..., list[dict]]) -> None:
        """A two-hour episode with a long tracklist, only three entries uncertain: the
        review sheet's long list."""
        url = "https://www.nts.live/shows/late-night-tapes/episodes/all-night-long"
        names = [
            ("Pharoah Sanders", "Harvest Time"),
            ("Björk", "Hunter (Live at Shepherds Bush)"),
            ("Hiroshi Yoshimura", "Blink"),
            ("Midori Takada", "Mr. Henri Rousseau's Dream"),
            ("Laraaji", "Being Here"),
            ("Sigur Rós", "Svefn-g-englar (Radio Edit)"),
            ("Suzanne Ciani", "Lixiviation"),
            ("Jon Hassell", "Chor Moiré"),
            ("Pauline Anna Strom", "Organic Cybernetics"),
            ("Gigi Masin", "Clouds"),
            ("Fennesz", "Rainfall (Reprise)"),
            ("Satoshi Ashikawa", "Still Space"),
            ("Ana Roxanne", "Slowdance"),
            ("Iasos", "Crystal Petals"),
            ("Beverly Glenn-Copeland", "Ever New"),
            ("Mariah", "Shinzo No Tobira"),
            ("Huerco S.", "Promises of Fertility"),
            ("Carl Stone", "Shing Kee"),
            ("Kaitlyn Aurelia Smith", "An Intention"),
            ("Joanna Brouk", "The Space Between"),
            ("Harold Budd", "Olancha Farewell"),
            ("Visible Cloaks", "Valve"),
            ("Mary Lattimore", "Wawona Bound"),
            ("Pan American", "Starlite"),
            ("Ryuichi Sakamoto", "Andata"),
            ("Grouper", "Heavy Water/I'd Rather Be Sleeping"),
            ("Hiroshi Yoshimura", "Water Copy"),
            ("Chuck Johnson", "Calico Lux"),
            ("Ellen Fullman", "Flowing Melody"),
            ("Hailu Mergia", "Hari Meru Meru"),
            ("Alice Coltrane", "Journey in Satchidananda"),
            ("Laurel Halo", "Sun to Solar"),
            ("Mica Levi", "Love"),
            ("Gas", "Pop 4"),
        ]
        # About four minutes each; the second hour has only estimated times.
        entries = [
            (artist, title, 90000 + n * 231000, n >= 17) for n, (artist, title) in enumerate(names)
        ]
        tracks = self._radio_tracks(url, entries)

        def uncertain(index: int, recording: str, artist: str, score: float) -> Issue:
            track = tracks[index]
            return Issue(
                id=f"uncertain_recording:{track.key}",
                kind=IssueKind.uncertain_recording,
                message=f"Is '{track.title}' one of these recordings in the library, or new?",
                subject=self._track_subject(track),
                candidates=[
                    IssueCandidate(
                        type=CandidateType.recording,
                        id=self.recordings[recording].id,
                        title=recording,
                        subtitle=artist,
                        score=score,
                    )
                ],
                choices=review_choices(score),
                blocking=False,
            )

        issues = [
            uncertain(1, "Hunter", "Björk", 78),
            uncertain(5, "Svefn-g-englar", "Sigur Rós", 84),
            uncertain(10, "Rainfall", "Fennesz", 71),
        ]
        proposal = self._radio_proposal(
            IncomingRadioShow(
                station=RadioStation.nts, slug="late-night-tapes", name="Late Night Tapes"
            ),
            IncomingRadioEpisode(
                slug="all-night-long",
                name="All night long",
                broadcast_at=datetime(2025, 4, 4, 22, tzinfo=UTC),
                url=url,
            ),
            entries,
            tracks,
            issues,
        )
        job(
            "all-night-long",
            ImportKind.nts,
            url,
            -45,
            state=JobState.needs_review,
            proposal=proposal.model_dump(mode="json"),
            log=log(-45, "started", "needs review: 3 open issue(s)"),
        )

    def fix_timestamps(self) -> None:
        """Fixed times for everything (import jobs have their own), and deterministic
        IDs for the derived rows (note links) the code under test creates."""
        self.session.flush()
        for table in (
            *TABLES,
            "artist_credit",
            "artist_credit_name",
            "track",
            "radio_episode",
            "radio_episode_track",
            "playlist_item",
            "note_link",
            "entity_tag",
        ):
            if table == "import_job":
                continue
            self.session.connection().execute(
                text(f"UPDATE {table} SET created_at = :at, updated_at = :at"), {"at": BASE_TIME}
            )
        self.session.connection().execute(
            text("UPDATE note_link SET id = md5(note_id::text || ':' || start::text)::uuid")
        )


def demo_settings(library_dir: Path, watch_dir: Path) -> Settings:
    """The demo's repositories: the library (managed) and three in the watch directory."""
    library, watch = library_dir.resolve(), watch_dir.resolve()
    return Settings(
        repositories={
            "library": Repository(path=library, managed=True),
            "downloads": Repository(path=watch / "Downloads", watched=True),
            "incoming": Repository(path=watch / "incoming", watched=True),
            "rips": Repository(path=watch / "rips"),
        }
    )


def repositories_json(settings: Settings) -> str:
    """``EP_REPOSITORIES`` for these settings."""
    return json.dumps(
        {name: r.model_dump(mode="json") for name, r in settings.repositories.items()},
        ensure_ascii=False,
    )


def seed(database_url: str, library_dir: Path, watch_dir: Path) -> None:
    music = (Path.home() / "Music").resolve()
    for directory in (library_dir, watch_dir):
        resolved = directory.resolve()
        if resolved == music or resolved.is_relative_to(music):
            raise SeedError(f"refusing to write under ~/Music: {directory}")
        if resolved.exists() and any(resolved.iterdir()):
            raise SeedError(f"not empty: {directory}")

    settings = demo_settings(library_dir, watch_dir)
    engine = create_engine(database_url)
    try:
        # Checked before migrating: a database with data is left exactly as it is.
        with engine.connect() as connection:
            for table in TABLES:
                if connection.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() and (
                    connection.execute(text(f"SELECT EXISTS (SELECT FROM {table})")).scalar()
                ):
                    raise SeedError(f"the database is not empty ({table} has rows)")
        config = Config(toml_file=SERVER_DIR / "pyproject.toml")
        config.attributes["database_url"] = database_url
        command.upgrade(config, "head")
        with Session(engine) as session:
            seeder = Seeder(session, settings)
            seeder.repositories()
            seeder.catalogue()
            seeder.radio()
            seeder.playlists()
            seeder.notes_and_tags()
            seeder.jobs()
            seeder.fix_timestamps()
            session.commit()
            counts = {
                model.__tablename__: session.exec(select(func.count()).select_from(model)).one()
                for model in (Artist, ReleaseGroup, Recording, Source, ImportJob)
            }
    finally:
        engine.dispose()
    print("seeded:", ", ".join(f"{n} {table}" for table, n in counts.items()))
    print(f"EP_REPOSITORIES='{repositories_json(settings)}'")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fill an empty database and library directory with a demo library."
    )
    parser.add_argument("--database-url", required=True, help="SQLAlchemy URL of an empty database")
    parser.add_argument("--library-dir", required=True, type=Path, help="empty or new directory")
    parser.add_argument(
        "--watch-dir", type=Path, help="for the watched folders (default: <library>/../watch)"
    )
    args = parser.parse_args()
    watch_dir = args.watch_dir or args.library_dir.parent / "watch"
    try:
        seed(args.database_url, args.library_dir, watch_dir)
    except SeedError as e:
        print(f"ep.seed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
