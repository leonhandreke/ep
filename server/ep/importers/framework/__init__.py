"""The import pipeline shared by every importer: fetch → resolve → match → proposal → apply.

An importer (``Importer``) fetches its input and resolves metadata into a ``Proposal``
(``build``), and, for kinds that download, downloads one medium (``download``). The
framework does the rest, identically for every kind:

- ``match_proposal``: maps incoming release groups, tracks and artists to the library
  with ``ep.matching`` (auto match, new, or an issue for the user). Releases resolved to
  MusicBrainz are matched too: by MBID, else against library rows without an MBID
  (which gain it on apply), and so are their artists. An incoming artist without an
  MBID is first looked up in MusicBrainz (``ep.importers.artist_lookup``, by a title
  it is credited on): found, it takes the MBID, so it matches the library by MBID (or
  a row without MBID by name, which gains it) and never a homonym with another MBID.
  Lookups are cached for the run; a MusicBrainz error is logged and ends lookups for
  the run, and the artists are matched by name. An issue offers its choices most
  likely first (``issue_choices``);
- ``run_job``: the job state machine. A job with open (blocking) issues stops at
  ``needs_review``; answers (``record_answers``) re-run it from the start, each stage
  consulting the answers by issue id, until nothing is open. Then it downloads and
  applies. Issues about ``optional`` tracks (radio tracklist entries), failed downloads
  and unreadable files do not block: the job applies without what they concern and
  stays in ``needs_review`` until they are answered (re-running it then adds it;
  everything else is reused);
- downloads (``_download``): cover URLs are fetched (``Importer.fetch_cover``) and
  each pending medium is downloaded into its own work
  directory of the job (``job_work_dir``), which survives failures and re-runs: a
  finished download is reused, a partial one is handed to the importer again (to resume
  or overwrite). A medium whose origin is already a source is not downloaded again. The
  work directory is removed when the job is done or dismissed;
- ``apply_proposal``: writes the catalogue rows, sources and cover in the job's single
  transaction, moving downloads to their place in the managed library
  (``Importer.library_path``), then the importer's own rows (``Importer.apply``).
  Idempotent: rows are reused by MBID, sources by location. Files written while
  applying are removed again if the transaction fails.

State machine::

    queued → running → needs_review ─(review / retry)→ queued
                     → applying → done ─(retry: creates nothing new)→ queued
                                → needs_review (optional tracks still open)
                     → failed ─(retry / review)→ queued
    queued, needs_review, failed ─(dismiss)→ dismissed

Jobs leave the inbox only as ``done`` or ``dismissed``. Any exception while running
makes the job ``failed`` with the error and a traceback in its log.
"""

import os
import traceback
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path

from sqlalchemy import event, update
from sqlmodel import Session, col, select

from ep import covers
from ep.credits import CreditPart, get_or_create_artist_credit
from ep.importers.framework._common import (
    credit_name,
    mb_artist_key,
    mb_credit,
    mb_release_artists,
    release_label,
    track_label,
)
from ep.importers.framework.context import (
    ATTENTION,
    CANCELLABLE,
    DISMISSABLE,
    PICK_ANY,
    RETRYABLE,
    REVIEWABLE,
    Applied,
    DownloadError,
    Importer,
    ImportFailed,
    JobCancelled,
    JobContext,
    answer_fits,
    record_answers,
    requeue,
)
from ep.importers.framework.downloads import (
    _download,
    fetch_image,
    fetch_incoming_image,
    sha256_file,
)
from ep.importers.framework.issues import existing
from ep.importers.framework.match import match_proposal
from ep.importers.framework.paths import discard_stale_work, discard_work, job_work_dir, safe_name
from ep.importers.musicbrainz import (
    ArtistNames,
    add_isrcs,
    credited_as,
    fill_latin_name,
    import_recording,
    import_release,
    needs_latin_name,
)
from ep.importers.proposal import (
    EmbeddedCover,
    ExistingTarget,
    FileCover,
    IncomingArtist,
    IncomingCreditPart,
    IncomingMedium,
    IncomingRelease,
    IncomingTrack,
    IssueKind,
    LogEntry,
    LogLevel,
    MusicBrainzTarget,
    NewTarget,
    Proposal,
    SkipTarget,
    TargetKind,
    UndecidedTarget,
)
from ep.matching.normalize import normalize
from ep.media_roots import is_within_media_roots
from ep.metadata.musicbrainz import MBArtist, MusicBrainz
from ep.models import (
    Artist,
    ArtistCredit,
    ImportJob,
    ImportKind,
    JobStage,
    JobState,
    Recording,
    ReleaseGroup,
    Source,
    SourceKind,
    Track,
)
from ep.models.base import utcnow
from ep.models.catalogue import EntityType, ExternalId
from ep.notes.tags import add_imported_tags
from ep.probe import ProbeError, probe
from ep.settings import Settings

# Running a job


def claim(session: Session, job_id: uuid.UUID) -> ImportJob | None:
    """Move a queued job to running; None if it is not queued (taken, or dismissed)."""
    result = session.exec(
        update(ImportJob)
        .where(col(ImportJob.id) == job_id, col(ImportJob.state) == JobState.queued)
        .values(
            state=JobState.running,
            stage=None,
            progress_done=0,
            progress_total=None,
            progress_item=None,
            error=None,
            updated_at=utcnow(),
        )
    )
    session.commit()
    if result.rowcount == 0:
        return None
    job = session.get(ImportJob, job_id)
    if job is not None:
        session.refresh(job)
    return job


def run_job(
    session: Session,
    job_id: uuid.UUID,
    importers: dict[ImportKind, Importer],
    musicbrainz: MusicBrainz,
    settings: Settings,
) -> JobState | None:
    """Run a queued job to ``needs_review``, ``done`` or ``failed``; returns the new state
    (None if the job was not queued)."""
    job = claim(session, job_id)
    if job is None:
        return None
    ctx = JobContext(session, job, musicbrainz, settings)
    try:
        ctx.load_answers()
        ctx.log("started" if not ctx.answers else f"started with {len(ctx.answers)} answer(s)")
        importer = importers[job.kind]
        proposal = importer.build(ctx)
        match_proposal(ctx, proposal)
        if _stop_for_review(ctx, proposal):
            return job.state
        _download(ctx, importer, proposal)
        if _stop_for_review(ctx, proposal):
            return job.state
        ctx.set_state(JobState.applying)
        ctx.stage(JobStage.apply)
        ctx.in_transaction = True
        summary = apply_proposal(ctx, importer, proposal)
        job.proposal = proposal.model_dump(mode="json")  # with the downloads' final paths
        job.state, job.stage = JobState.done, None
        ctx.log(summary)
        if waiting := proposal.open_issues():
            # Only non-blocking issues are open (optional tracks, failed downloads):
            # applied without them, back in the inbox.
            job.state = JobState.needs_review
            ctx.log(f"applied; needs review: {len(waiting)} open issue(s) left out for now")
        session.commit()
    except JobCancelled:
        session.rollback()
        job = session.get_one(ImportJob, job_id)
        job.stage, job.progress_item = None, None
        job.log = [*job.log, _entry(LogLevel.info, "cancelled")]
        session.commit()
        discard_work(settings.library_dir, job_id)
    except Exception as e:  # the job fails; it stays in the inbox for a retry
        _fail(ctx, job_id, e)
    else:
        # Failed downloads keep their partial files for the retry.
        if not any(i.kind is IssueKind.download_failed for i in proposal.open_issues()):
            discard_work(settings.library_dir, job_id)
    return session.get_one(ImportJob, job_id).state


def _stop_for_review(ctx: JobContext, proposal: Proposal) -> bool:
    proposal.issues = ctx.issues
    ctx.job.proposal = proposal.model_dump(mode="json")
    if blocking := proposal.blocking_issues():
        ctx.set_state(JobState.needs_review)
        ctx.log(f"needs review: {len(blocking)} open issue(s)")
        return True
    ctx.save()
    return False


def _fail(ctx: JobContext, job_id: uuid.UUID, error: Exception) -> None:
    session = ctx.session
    log = list(ctx.job.log) if ctx.in_transaction else None
    session.rollback()
    for action in reversed(ctx.rollback_actions):
        try:
            action()
        except OSError as e:
            log = [*(log or ctx.job.log), _entry(LogLevel.warning, f"undo failed: {e}")]
    job = session.get_one(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if log is not None:  # entries written in the failed apply transaction
        job.log = log
    if job.state is JobState.dismissed:  # cancelled while it went wrong: stays cancelled
        job.log = [*job.log, _entry(LogLevel.info, "cancelled")]
        session.commit()
        discard_work(ctx.settings.library_dir, job_id)
        return
    message = str(error) if isinstance(error, ImportFailed) else f"{type(error).__name__}: {error}"
    job.state, job.error = JobState.failed, message
    job.log = [*job.log, _entry(LogLevel.error, message)]
    if not isinstance(error, ImportFailed):
        trace = "".join(traceback.format_exception(error, limit=-5))
        job.log = [*job.log, _entry(LogLevel.error, trace)]
    session.commit()


def _entry(level: LogLevel, message: str) -> dict:
    return LogEntry(at=utcnow(), level=level, message=message).model_dump(mode="json")


# Downloads


# Review


# Matching


# Applying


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

    def fill_latin_names(self) -> None:
        """Library artists of the proposal's MusicBrainz artists named while matching
        (``_name_mb_artist``) that still have the MusicBrainz name in another script
        take the Latin-script one (``fill_latin_name``), credited by the import or not.
        Skipped artists are left to ``import_release``, which looks them up itself."""
        for incoming in self.proposal.artists:
            if (
                incoming.mbid is None
                or incoming.original_name is None
                or incoming.target.kind is TargetKind.skip
                or (artist := self._artist_by_mbid(incoming.mbid)) is None
                or not needs_latin_name(artist, incoming.original_name)
            ):
                continue
            names = ArtistNames(
                incoming.name, incoming.sort_name or incoming.name, incoming.original_name
            )
            if fill_latin_name(artist, names):
                self.ctx.log(f"artist {incoming.original_name!r} renamed to {artist.name!r}")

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
                        log=self.ctx.log,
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
        release_group = import_release(
            self.session,
            mb_release,
            prematched,
            artists=self.mb_artists(mb_release_artists(mb_release)),
            release_group=given,
            tags=release.tags,
            musicbrainz=self.ctx.musicbrainz,
            log=self.ctx.log,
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
        if release_group.cover_path or release.cover is None:
            return
        data: bytes | None = None
        try:
            match release.cover:
                case EmbeddedCover(medium_key=key):
                    found = probe(Path(self.proposal.medium(key).path or "")).cover
                    data = found.data if found else None
                case FileCover(path=path):
                    if is_within_media_roots(Path(path), self.ctx.settings.media_roots):
                        data = Path(path).read_bytes()
                    else:
                        self.ctx.log(f"cover {path} is outside the media roots", LogLevel.warning)
        except (OSError, ProbeError) as e:
            self.ctx.log(f"cover not read: {e}", LogLevel.warning)
        if data is None:
            return
        try:
            covers.set_release_group_cover(release_group, data, self.ctx.settings.library_dir)
        except ValueError as e:
            self.ctx.log(f"cover not used: {e}", LogLevel.warning)
            return
        written = Path(release_group.cover_path or "")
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
            if not on_medium:
                continue
            file = self._file_source(medium)
            self.applied.files[medium.key] = file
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
        if Path(medium.path).is_relative_to(self.ctx.work_dir):
            medium.path = str(self._place(medium, Path(medium.path)))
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
        base = library / relative
        if not base.resolve().is_relative_to(library.resolve()) or relative.is_absolute():
            raise ValueError(f"library path {relative} is outside the library")
        target = base.with_name(base.name + downloaded.suffix)
        number = 1
        while target.exists() and not target.samefile(downloaded):
            number += 1
            target = base.with_name(f"{base.name} ({number}){downloaded.suffix}")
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

    def count_new(session: Session, *_: object) -> None:
        created.update(type(row).__tablename__ for row in session.new)

    event.listen(ctx.session, "before_flush", count_new)
    try:
        applier = _Applier(ctx, importer, proposal)
        applier.fill_latin_names()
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
    summary = ", ".join(f"{table} {created[table]}" for table in tables if created[table])
    return f"done, created: {summary}" if summary else "done: nothing new to import"


# File facts


__all__ = [
    "ATTENTION",
    "CANCELLABLE",
    "DISMISSABLE",
    "PICK_ANY",
    "RETRYABLE",
    "REVIEWABLE",
    "Applied",
    "DownloadError",
    "ImportFailed",
    "Importer",
    "IncomingArtist",
    "JobCancelled",
    "JobContext",
    "answer_fits",
    "apply_proposal",
    "credit_name",
    "discard_stale_work",
    "discard_work",
    "existing",
    "fetch_image",
    "fetch_incoming_image",
    "job_work_dir",
    "match_proposal",
    "mb_credit",
    "record_answers",
    "release_label",
    "requeue",
    "run_job",
    "safe_name",
    "sha256_file",
    "track_label",
]
