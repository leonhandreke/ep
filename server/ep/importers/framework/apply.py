"""Applying a fully decided proposal: the library rows, sources, covers and files it
writes, in the job's apply transaction.
"""

import os
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path

from sqlalchemy import event
from sqlmodel import Session, select

from ep import covers
from ep.credits import CreditPart, get_or_create_artist_credit
from ep.importers.albums import EditionConflict, follow_edition
from ep.importers.framework._common import (
    credit_name,
    mb_artist_key,
    mb_release_artists,
    release_label,
    track_label,
)
from ep.importers.framework.context import Applied, Importer, ImportFailed, JobContext
from ep.importers.framework.paths import library_file
from ep.importers.mb_releases import mb_release_label
from ep.importers.musicbrainz import (
    add_isrcs,
    credited_as,
    import_recording,
    import_release,
)
from ep.importers.proposal import (
    EmbeddedCover,
    ExistingTarget,
    FileCover,
    IncomingCreditPart,
    IncomingMedium,
    IncomingRelease,
    IncomingTrack,
    LogLevel,
    MusicBrainzTarget,
    NewTarget,
    Proposal,
    SkipTarget,
    TargetKind,
    UndecidedTarget,
)
from ep.matching.normalize import normalize
from ep.metadata.musicbrainz import MBArtist
from ep.models import Artist, ArtistCredit, Recording, ReleaseGroup, Source, SourceKind, Track
from ep.models.catalogue import EntityType, ExternalId
from ep.notes.tags import add_imported_tags
from ep.probe import ProbeError, probe


class _LazyArtists(Mapping[uuid.UUID, Artist | None]):
    """Artist MBID -> the applier's library artist, looked up (or created) on first
    access; membership does not create anything."""

    def __init__(self, applier: _Applier, keys: dict[uuid.UUID, str]) -> None:
        self._applier = applier
        self._keys = keys

    def __getitem__(self, mbid: uuid.UUID) -> Artist | None:
        return self._applier.artist(self._keys[mbid])

    def __contains__(self, mbid: object) -> bool:
        return mbid in self._keys

    def __iter__(self) -> Iterator[uuid.UUID]:
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)


class _Applier:
    """Writes a fully decided proposal; see ``apply_proposal``."""

    def __init__(self, ctx: JobContext, importer: Importer, proposal: Proposal) -> None:
        self.ctx = ctx
        self.importer = importer
        self.session = ctx.session
        self.proposal = proposal
        self.artists: dict[str, Artist] = {}
        self.applied = Applied()
        # New recordings of this job by identity (``_identities``): two incoming tracks
        # that are the same recording (a radio tracklist playing it twice) become one.
        self.new_recordings: dict[tuple[str, str], Recording] = {}

    def artist(self, key: str) -> Artist:
        if key in self.artists:
            return self.artists[key]
        incoming = self.proposal.artist(key)
        target = incoming.target
        artist: Artist | None = None
        if isinstance(target, ExistingTarget):
            artist = self.session.get_one(Artist, target.id)
            if artist.mbid is None and incoming.mbid and not self._artist_by_mbid(incoming.mbid):
                artist.mbid = incoming.mbid
        elif incoming.mbid:
            artist = self._artist_by_mbid(incoming.mbid)
        if artist is None:
            artist = Artist(
                mbid=incoming.mbid,
                name=incoming.name,
                sort_name=incoming.sort_name or incoming.name,
                original_name=incoming.original_name,
                disambiguation=incoming.disambiguation,
                type=incoming.type,
            )
            self.session.add(artist)
        self.artists[key] = artist
        return artist

    def _artist_by_mbid(self, mbid: uuid.UUID) -> Artist | None:
        return self.session.exec(select(Artist).where(Artist.mbid == mbid)).first()

    def mb_artists(self, artists: Iterable[MBArtist]) -> Mapping[uuid.UUID, Artist | None]:
        """The decided library artists for MusicBrainz artists (``import_release``);
        skipped ones are left to it (found or created if it needs them). Each is looked
        up (or created) only when ``import_release`` credits it: a recording already in
        the library keeps its credit, and its artists are not needed."""
        keys = {
            artist.key
            for artist in self.proposal.artists
            if artist.target.kind is not TargetKind.skip
        }
        return _LazyArtists(
            self,
            {artist.id: key for artist in artists if (key := mb_artist_key(artist.id)) in keys},
        )

    def credit(self, parts: Sequence[IncomingCreditPart]) -> ArtistCredit:
        credit = []
        for part in parts:
            artist = self.artist(part.artist_key)
            credit.append(
                CreditPart(artist, credited_as(artist, part.credited_name), part.join_phrase)
            )
        return get_or_create_artist_credit(self.session, credit)

    def recording(self, track: IncomingTrack) -> Recording | None:
        target = track.target
        recording: Recording | None = None
        if track.optional and self._waiting(track):
            self.ctx.log(f"left out until reviewed: {track_label(track)}")
            return None
        if track.medium_key and self.proposal.medium(track.medium_key).download:
            self.ctx.log(f"left out until downloaded: {track_label(track)}")
            return None
        match target:
            case SkipTarget():
                return None
            case ExistingTarget():
                recording = self.session.get_one(Recording, target.id)
                self._attach_mbid(recording, track)
            case MusicBrainzTarget():
                recording = self.session.exec(
                    select(Recording).where(Recording.mbid == target.mbid)
                ).first()
                if recording is None:
                    mb_recording = self.ctx.musicbrainz.get_recording(target.mbid)
                    artists = [part.artist for part in mb_recording.artist_credit]
                    recording = import_recording(
                        self.session,
                        mb_recording,
                        self.mb_artists(artists),
                        musicbrainz=self.ctx.musicbrainz,
                    )
            case NewTarget():
                identities = self._identities(track)
                recording = next(
                    (self.new_recordings[i] for i in identities if i in self.new_recordings),
                    None,
                )
                if recording is None:
                    recording = Recording(
                        mbid=track.mbid,
                        title=track.title,
                        artist_credit_id=self.credit(track.credit).id,
                        length_ms=track.length_ms,
                    )
                    self.session.add(recording)
                for identity in identities:
                    self.new_recordings.setdefault(identity, recording)
            case UndecidedTarget():
                raise AssertionError(f"track {track.key} is undecided")
        assert recording is not None
        if track.isrcs:
            add_isrcs(self.session, recording.id, track.isrcs)
        if track.external_ids:
            self._external_ids(recording, track)
        self.applied.recordings[track.key] = recording
        return recording

    def _identities(self, track: IncomingTrack) -> list[tuple[str, str]]:
        """What makes a new recording the same as another one of this job: its MBID;
        for optional tracks (radio entries, which repeat) also its ISRCs and external
        IDs and the normalised artist and title text."""
        identities = [("mbid", str(track.mbid))] if track.mbid else []
        if track.optional:
            identities += [("isrc", isrc) for isrc in track.isrcs]
            identities += [(e.scheme, e.value) for e in track.external_ids]
            text = f"{normalize(credit_name(track.credit))}\n{normalize(track.title)}"
            identities.append(("text", text))
        return identities

    def _attach_mbid(self, recording: Recording, track: IncomingTrack) -> None:
        """A library recording without an MBID gains the MBID of the incoming track
        matched to it (like artists and release groups), unless another recording has
        it or another track of this job, matched to the same recording, has another
        MBID (then which one it is stays open)."""
        if recording.mbid is not None or track.mbid is None:
            return
        others = {
            other.mbid
            for other in self.proposal.all_tracks()
            if isinstance(other.target, ExistingTarget)
            and other.target.id == recording.id
            and other.mbid is not None
        }
        if others != {track.mbid}:
            self.ctx.log(
                f"{track_label(track)}: MusicBrainz recording not attached, other tracks of "
                "this import matched to the same recording have other MBIDs",
                LogLevel.warning,
            )
            return
        taken = select(Recording.id).where(Recording.mbid == track.mbid)
        if self.session.exec(taken).first() is None:
            recording.mbid = track.mbid

    def _waiting(self, track: IncomingTrack) -> bool:
        """An optional track waiting for an answer: about itself, or about an artist of
        the new recording it would become."""
        if track.target.kind is TargetKind.undecided:
            return True
        return isinstance(track.target, NewTarget) and any(
            self.proposal.artist(part.artist_key).target.kind is TargetKind.undecided
            for part in track.credit
        )

    def _external_ids(self, recording: Recording, track: IncomingTrack) -> None:
        self.session.flush()
        known = set(
            self.session.exec(
                select(ExternalId.scheme, ExternalId.value).where(
                    ExternalId.entity_type == EntityType.recording,
                    ExternalId.entity_id == recording.id,
                )
            ).all()
        )
        for external in track.external_ids:
            if (external.scheme, external.value) not in known:
                known.add((external.scheme, external.value))
                self.session.add(
                    ExternalId(
                        entity_type=EntityType.recording,
                        entity_id=recording.id,
                        scheme=external.scheme,
                        value=external.value,
                    )
                )

    def release(self, release: IncomingRelease) -> None:
        target = release.target
        if target.kind is TargetKind.skip:
            return
        if release.release_mbid is not None:
            release_group = self._musicbrainz_release(release)
        else:
            if isinstance(target, ExistingTarget):
                release_group = self.session.get_one(ReleaseGroup, target.id)
            else:
                release_group = ReleaseGroup(
                    mbid=release.mbid,
                    title=release.title,
                    artist_credit_id=self.credit(release.credit).id,
                    type=release.type,
                    date=release.date,
                    barcode=release.barcode,
                )
                self.session.add(release_group)
                # Only for a release group the import creates (``ep.notes.tags``).
                add_imported_tags(
                    self.session, EntityType.release_group, release_group.id, release.tags
                )
            self.session.flush()
            positions = {(t.disc, t.position) for t in release_group.tracks}
            for track in release.tracks:
                recording = self.recording(track)
                if recording is None or (track.disc, track.position) in positions:
                    continue
                title = track.title if track.title != recording.title else None
                self.session.add(
                    Track(
                        release_group_id=release_group.id,
                        recording_id=recording.id,
                        disc=track.disc,
                        position=track.position,
                        title=title,
                    )
                )
                positions.add((track.disc, track.position))
        self.applied.release_groups[release.key] = release_group
        self._cover(release, release_group)

    def _musicbrainz_release(self, release: IncomingRelease) -> ReleaseGroup:
        assert release.release_mbid is not None
        mb_release = self.ctx.mb_release(release.release_mbid)
        prematched = {
            track.mb_track_id: self.session.get_one(Recording, track.target.id)
            for track in release.tracks
            if isinstance(track.target, ExistingTarget) and track.mb_track_id
        }
        given = (
            self.session.get_one(ReleaseGroup, release.target.id)
            if isinstance(release.target, ExistingTarget)
            else None
        )
        followed: int | None = None
        if given is not None and given.release_mbid not in (None, mb_release.id):
            # Matching found it is to follow this edition (``match._follows_edition``).
            assert given.release_mbid is not None
            try:
                given, followed = follow_edition(self.ctx, given.release_mbid, mb_release)
            except EditionConflict as e:
                raise ImportFailed(
                    f"{release_label(release)!r}: the library album cannot follow MusicBrainz "
                    f"release {mb_release.id}: {e}"
                ) from e
        release_group = import_release(
            self.session,
            mb_release,
            prematched,
            artists=self.mb_artists(mb_release_artists(mb_release)),
            release_group=given,
            tags=release.tags,
            musicbrainz=self.ctx.musicbrainz,
        )
        if followed is not None:
            self.session.expire(release_group, ["tracks"])
            self.ctx.log(
                f"album {release_group.title!r} now follows {mb_release_label(mb_release)}, "
                f"another edition with all its tracks: "
                f"{len(release_group.tracks) - followed} track(s) added",
                LogLevel.warning,
            )
        by_track_id = {
            mb_track.id: (medium.position or index, mb_track.position)
            for index, medium in enumerate(mb_release.media, start=1)
            for mb_track in medium.tracks
        }
        rows = {(t.disc, t.position): t for t in release_group.tracks}
        for track in release.tracks:
            if track.target.kind is TargetKind.skip:
                continue
            position = by_track_id.get(track.mb_track_id) if track.mb_track_id else None
            if position is None:
                raise ValueError(
                    f"track {track.key} of MusicBrainz release {release.release_mbid} "
                    "has no track MBID of that release (mb_track_id)"
                )
            recording = rows[position].recording
            if track.isrcs:
                add_isrcs(self.session, recording.id, track.isrcs)
            self.applied.recordings[track.key] = recording
        return release_group

    def _cover(self, release: IncomingRelease, release_group: ReleaseGroup) -> None:
        if release_group.cover_uri or release.cover is None:
            return
        data: bytes | None = None
        try:
            match release.cover:
                case EmbeddedCover(medium_key=key):
                    uri = self.proposal.medium(key).path
                    found = probe(self.ctx.local_path(uri)).cover if uri else None
                    data = found.data if found else None
                case FileCover(path=uri):
                    data = self.ctx.local_path(uri).read_bytes()
        except (OSError, ProbeError, ValueError) as e:  # ValueError: not in a repository
            self.ctx.log(f"cover not read: {e}", LogLevel.warning)
        if data is None:
            return
        try:
            covers.set_release_group_cover(release_group, data, self.ctx.settings)
        except ValueError as e:
            self.ctx.log(f"cover not used: {e}", LogLevel.warning)
            return
        written = covers.cover_file(release_group.cover_uri or "", self.ctx.settings)
        if written is not None:
            self.ctx.rollback_actions.append(lambda: written.unlink(missing_ok=True))

    def sources(self) -> None:
        """File sources for the media, and slices for tracks with a time range. An
        optional track left out (waiting for review) still gets its slice, without a
        recording; it is identified (gains the recording) once the track is applied."""
        tracks = self.proposal.all_tracks()
        recordings = self.applied.recordings
        for medium in self.proposal.media:
            if not medium.path:
                continue
            on_medium = [
                (track, recordings.get(track.key))
                for track in tracks
                if track.medium_key == medium.key
                and (track.key in recordings or (track.optional and track.start_ms is not None))
            ]
            radio = self.proposal.radio is not None and self.proposal.radio.medium_key == medium.key
            if not on_medium and not radio:
                continue
            file = self._file_source(medium)
            self.applied.files[medium.key] = file
            if not on_medium:  # a radio episode whose entries have no times: no slices
                continue
            [(first, recording), *more] = on_medium
            whole = not more and first.start_ms is None and first.end_ms is None
            if whole and recording is not None and file.recording_id in (None, recording.id):
                file.recording_id = recording.id
                self.applied.sources[first.key] = file
                continue
            existing_slices = {(s.start_ms, s.end_ms, s.recording_id): s for s in file.children}
            for track, recording in on_medium:
                recording_id = recording.id if recording is not None else None
                start = track.start_ms or 0
                source = existing_slices.get((start, track.end_ms, recording_id))
                if source is None and recording_id is not None:
                    source = existing_slices.pop((start, track.end_ms, None), None)
                    if source is not None:
                        source.recording_id = recording_id
                if source is None:
                    source = Source(
                        kind=SourceKind.slice,
                        parent_id=file.id,
                        start_ms=start,
                        end_ms=track.end_ms,
                        recording_id=recording_id,
                        duration_ms=(track.end_ms - start) if track.end_ms else None,
                    )
                    self.session.add(source)
                existing_slices[(start, track.end_ms, recording_id)] = source
                self.applied.sources[track.key] = source

    def _file_source(self, medium: IncomingMedium) -> Source:
        assert medium.path is not None
        local = self.ctx.local_path(medium.path)
        if local.is_relative_to(self.ctx.work_dir):
            medium.path = self.ctx.uri_of(self._place(medium, local))
        found = self.session.exec(
            select(Source).where(Source.kind == SourceKind.file, Source.uri == medium.path)
        ).first()
        if found is not None:
            return found
        parent_id = None
        if medium.origin is not None:
            origin = self.session.exec(
                select(Source).where(
                    Source.kind == medium.origin.kind, Source.uri == medium.origin.uri
                )
            ).first()
            if origin is None:
                origin = Source(kind=medium.origin.kind, uri=medium.origin.uri)
                self.session.add(origin)
            parent_id = origin.id
        source = Source(
            kind=SourceKind.file,
            uri=medium.path,
            parent_id=parent_id,
            managed=medium.managed,
            media_type=medium.media_type,
            codec=medium.codec,
            duration_ms=medium.duration_ms,
            size=medium.size,
            sha256=medium.sha256,
            sample_rate=medium.sample_rate,
            bit_depth=medium.bit_depth,
            bit_rate=medium.bit_rate,
            channels=medium.channels,
            meta={"import_job_id": str(self.ctx.job.id)},
        )
        self.session.add(source)
        return source

    def _place(self, medium: IncomingMedium, downloaded: Path) -> Path:
        """Put a download at its place in the managed library: a hard link (the work
        directory keeps the download until the job is done, so a failed apply loses
        nothing), else a move that is undone if the transaction fails."""
        library = self.ctx.settings.library_dir
        relative = self.importer.library_path(self.proposal, medium)
        target = library_file(library, relative, downloaded.suffix)
        number = 1
        while target.exists() and not target.samefile(downloaded):
            number += 1
            target = library_file(library, relative, downloaded.suffix, number)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            return target  # linked by an earlier, interrupted apply
        try:
            os.link(downloaded, target)
            self.ctx.rollback_actions.append(lambda: target.unlink(missing_ok=True))
        except OSError:
            downloaded.replace(target)
            self.ctx.rollback_actions.append(lambda: _move(target, downloaded))
        return target


def _move(source: Path, destination: Path) -> None:
    source.replace(destination)


def apply_proposal(ctx: JobContext, importer: Importer, proposal: Proposal) -> str:
    """Write a proposal without open issues; flushes, the caller commits. Returns a
    summary of the rows created."""
    created: Counter[str] = Counter()
    new_rows: list[object] = []

    def count_new(session: Session, *_: object) -> None:
        created.update(type(row).__tablename__ for row in session.new)
        new_rows.extend(session.new)

    event.listen(ctx.session, "before_flush", count_new)
    try:
        applier = _Applier(ctx, importer, proposal)
        for release in proposal.releases:
            applier.release(release)
        for track in proposal.loose_tracks:
            applier.recording(track)
        ctx.session.flush()
        applier.sources()
        ctx.session.flush()
        importer.apply(ctx, proposal, applier.applied)
        ctx.session.flush()
    finally:
        event.remove(ctx.session, "before_flush", count_new)
    tables = ("artist", "release_group", "recording", "track", "source", "external_id")
    ctx.job.created = {table: created[table] for table in tables if created[table]}
    ctx.job.created_entities = _created_entities(new_rows)
    summary = ", ".join(f"{table} {created[table]}" for table in tables if created[table])
    return f"done, created: {summary}" if summary else "done: nothing new to import"


def _created_entities(rows: Sequence[object]) -> list[dict[str, str]]:
    """The created artists, release groups and loose recordings (``ImportJob.
    created_entities``); after the flush, so every track's recording is set."""
    on_tracks = {row.recording_id for row in rows if isinstance(row, Track)}
    kinds = [
        (ReleaseGroup, EntityType.release_group),
        (Recording, EntityType.recording),
        (Artist, EntityType.artist),
    ]
    return [
        {"type": kind.value, "id": str(row.id)}
        for model, kind in kinds
        for row in rows
        if isinstance(row, model) and not (model is Recording and row.id in on_tracks)
    ]
