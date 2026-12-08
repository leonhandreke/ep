"""Downloads after review: pending media (and cover URLs) are fetched into the job's work
directory, probed, and reused by later runs.
"""

import hashlib
import shutil
from pathlib import Path

from pydantic import ValidationError
from sqlmodel import col, select

from ep import covers
from ep.importers.framework.context import DownloadError, Importer, JobContext
from ep.importers.proposal import (
    SKIP,
    Choice,
    FileCover,
    IncomingImage,
    IncomingMedium,
    Issue,
    IssueKind,
    LogLevel,
    Proposal,
    Subject,
    SubjectType,
    TargetKind,
    UrlCover,
    issue_id,
)
from ep.metadata.musicbrainz import MusicBrainzError, cover_url_release, release_group_cover_url
from ep.metadata.web import WebError, WebNotFound
from ep.models import JobStage, Source, SourceKind
from ep.probe import ProbeError, probe


def _download(ctx: JobContext, importer: Importer, proposal: Proposal) -> None:
    used = proposal.used_media()
    pending = [medium for medium in proposal.media if medium.download and medium.key in used]
    for release in proposal.releases:
        if isinstance(release.cover, UrlCover) and release.target.kind is not TargetKind.skip:
            path = fetch_image(ctx, importer, release.cover.url)
            if path is None and release.cover.fallback is not None:
                ctx.log("cover not fetched: trying the picture embedded in the downloaded file")
            release.cover = FileCover(path=ctx.uri_of(path)) if path else release.cover.fallback
    if not pending:
        return
    ctx.stage(JobStage.download, len(pending))
    failed: list[Issue] = []
    for medium in pending:
        subject = Subject(type=SubjectType.medium, key=medium.key, label=_medium_label(medium))
        issue = Issue(
            id=issue_id(IssueKind.download_failed, medium.key),
            kind=IssueKind.download_failed,
            message="",
            subject=subject,
            choices=[Choice.retry, Choice.skip],
        )
        if (answer := ctx.answers.get(issue.id)) and answer.choice is Choice.skip:
            issue.message = "download skipped"
            ctx.raise_issue(issue)
            _skip_medium(proposal, medium.key)
        elif (error := ctx.download_errors.get(medium.key)) is not None:
            # Failed already in this run (``download_early``): not tried again.
            issue.message = f"download failed: {error}"
            ctx.raise_issue(issue)
            failed.append(issue)
        elif (path := _already_downloaded(ctx, medium)) is not None:
            ctx.log(f"{_medium_label(medium)} is in the library already: {path}")
            medium.path, medium.download, medium.managed = path, False, True
        else:
            try:
                _download_medium(ctx, importer, medium)
            except DownloadError as e:
                issue.message = f"download failed: {e}"
                ctx.raise_issue(issue)
                failed.append(issue)
        ctx.advance()
    # With anything else to import, failed downloads do not hold the job up: it applies
    # without their tracks (a retry downloads and adds them).
    if failed and any(not medium.download for medium in proposal.media if medium.key in used):
        for issue in failed:
            issue.blocking = False


def download_early(ctx: JobContext, importer: Importer, medium: IncomingMedium) -> Path | None:
    """Download a pending medium while building, for an importer that needs its audio
    then (radio fingerprints): as the download stage would (the file of an earlier
    import from the same origin, else a download into the job's work directory, reused
    by later runs), so that stage finds it done. Returns the local file; None if the
    user skipped the download or it failed (logged; the download stage raises the
    issue for it without trying again)."""
    if not medium.download:
        return ctx.local_path(medium.path) if medium.path else None
    skip = ctx.answers.get(issue_id(IssueKind.download_failed, medium.key))
    if (skip and skip.choice is Choice.skip) or medium.key in ctx.download_errors:
        return None
    if (path := _already_downloaded(ctx, medium)) is not None:
        ctx.log(f"{_medium_label(medium)} is in the library already: {path}")
        medium.path, medium.download, medium.managed = path, False, True
        return ctx.local_path(path)
    stage = ctx.job.stage
    ctx.stage(JobStage.download, 1)
    try:
        _download_medium(ctx, importer, medium)
    except DownloadError as e:
        ctx.log(f"download failed: {e}", LogLevel.warning)
        ctx.download_errors[medium.key] = str(e)
        return None
    finally:
        if stage is not None:  # back to building
            ctx.stage(stage)
    assert medium.path is not None
    return ctx.local_path(medium.path)


def fetch_image(ctx: JobContext, importer: Importer, url: str) -> Path | None:
    """A cover image from the web (``Importer.fetch_cover``), saved in the job's work
    directory (reused by later runs); None (logged) if it cannot be fetched or is not an
    image: the import goes on without it.

    A Cover Art Archive release cover (``cover_art_url``) that is not there (404: the
    release has no front cover) falls back on its release group's: the front cover of
    another release of the group, as the Cover Art Archive picks it. The release group
    is that of the release (``JobContext.mb_release``, which the importer looked up
    already)."""
    try:
        return _fetch_image(ctx, importer, url)
    except WebNotFound as e:
        if (fallback := _release_group_cover(ctx, url)) is None:
            ctx.log(f"cover not fetched: {e}", LogLevel.warning)
            return None
        ctx.log(f"no front cover for the release, trying its release group's: {fallback}")
        return fetch_image(ctx, importer, fallback)
    except WebError as e:
        ctx.check_relay()
        ctx.log(f"cover not fetched: {e}", LogLevel.warning)
        return None


def _release_group_cover(ctx: JobContext, url: str) -> str | None:
    """The Cover Art Archive URL of the release group's cover for one of a release;
    None for another URL, or if the release cannot be looked up (logged)."""
    if (release_mbid := cover_url_release(url)) is None:
        return None
    try:
        group = ctx.mb_release(release_mbid).release_group
    except (MusicBrainzError, ValidationError) as e:
        ctx.log(f"release {release_mbid} not looked up for its cover: {e}", LogLevel.warning)
        return None
    return release_group_cover_url(url, group.id) if group is not None else None


def _fetch_image(ctx: JobContext, importer: Importer, url: str) -> Path | None:
    """``fetch_image`` of one URL; raises ``WebError``."""
    directory = ctx.work_dir / "covers"
    name = hashlib.sha256(url.encode()).hexdigest()[:16]
    if found := sorted(directory.glob(f"{name}.*")):
        return found[0]
    data = importer.fetch_cover(url, proxy=ctx.proxy())
    if (extension := covers.image_extension(data)) is None:
        ctx.log(f"cover {url} is not a JPEG, PNG or WebP image", LogLevel.warning)
        return None
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}{extension}"
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(data)
    partial.replace(path)
    ctx.log(f"cover fetched: {url}")
    return path


def fetch_incoming_image(ctx: JobContext, importer: Importer, image: IncomingImage) -> None:
    """Fetch an ``IncomingImage`` (if not fetched yet) and set its ``path`` (a URI)."""
    if image.path is None or not _is_file(ctx, image.path):
        path = fetch_image(ctx, importer, image.url)
        image.path = ctx.uri_of(path) if path else None


def _is_file(ctx: JobContext, uri: str) -> bool:
    try:
        return ctx.local_path(uri).is_file()
    except ValueError:  # InvalidUri, NotInRepository
        return False


def _medium_dir(ctx: JobContext, medium: IncomingMedium) -> Path:
    return ctx.work_dir / hashlib.sha256(medium.key.encode()).hexdigest()[:16]


def _download_medium(ctx: JobContext, importer: Importer, medium: IncomingMedium) -> None:
    """Download into the medium's work directory: ``partial/`` while the importer works,
    the file itself once it succeeded (and is readable as audio)."""
    directory = _medium_dir(ctx, medium)
    done = next((p for p in sorted(directory.glob("*")) if p.is_file()), None)
    if done is not None:
        ctx.log(f"using the download of an earlier run: {done.name}")
    else:
        partial = directory / "partial"
        partial.mkdir(parents=True, exist_ok=True)
        file = importer.download(ctx, medium, partial)
        if not file.is_file() or file.parent != partial:
            raise ValueError(f"download returned {file}, not a file in {partial}")
        done = directory / file.name
        file.replace(done)
        shutil.rmtree(partial)
    try:
        result = probe(done)
        sha256 = sha256_file(done)
    except (ProbeError, OSError) as e:
        done.unlink(missing_ok=True)  # download it again on retry
        raise DownloadError(f"the downloaded file cannot be read as audio: {e}") from e
    medium.path, medium.download, medium.managed = ctx.uri_of(done), False, True
    for name, value in result.audio_facts().items():
        setattr(medium, name, value)
    medium.sha256 = sha256


def _already_downloaded(ctx: JobContext, medium: IncomingMedium) -> str | None:
    """The file of an earlier import from the same origin, if it is still there."""
    if medium.origin is None:
        return None
    origins = select(Source.id).where(
        Source.kind == medium.origin.kind, Source.uri == medium.origin.uri
    )
    files = ctx.session.exec(
        select(Source.uri).where(Source.kind == SourceKind.file, col(Source.parent_id).in_(origins))
    ).all()
    return next((uri for uri in files if uri and _is_file(ctx, uri)), None)


def _medium_label(medium: IncomingMedium) -> str:
    return medium.path or (medium.origin.uri if medium.origin else medium.key)


def _skip_medium(proposal: Proposal, key: str) -> None:
    for track in proposal.all_tracks():
        if track.medium_key == key:
            track.target = SKIP


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()
