"""Repositories (``ep.repositories``): configured in the settings, listed here with what
EP knows about them.

``GET /repositories`` lists them with ``status`` (``importing``, ``idle``), the
watcher's ``baseline_at`` and ``last_import_at`` (jobs record the repository whose
watcher, or scan, queued them). ``POST /repositories/{name}/scan`` queues imports for
the album folders already there that are not imported or queued yet.
"""

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Body
from sqlmodel import Session, col, func, select

from ep.api.deps import SessionDep, SettingsDep
from ep.api.errors import NOT_FOUND, not_found, unprocessable
from ep.api.inputs import check_folder_input
from ep.api.reads.imports import job_summaries
from ep.api.schemas import ImportJobSummary, RepositoryRead, RepositoryScan, RepositoryStatus
from ep.jobs.watcher import folders_to_import, queue_folders
from ep.models import ImportJob, JobState, RepositoryState
from ep.models.base import utcnow
from ep.repositories import make_uri, parse_uri
from ep.settings import Settings

router = APIRouter(prefix="/repositories", tags=["repositories"])


def _reads(session: Session, settings: Settings, names: list[str]) -> list[RepositoryRead]:
    """Repositories with their state, status and last import (two queries)."""
    baselines: dict[str, datetime] = dict(
        session.exec(
            select(RepositoryState.name, RepositoryState.baseline_at).where(
                col(RepositoryState.name).in_(names)
            )
        ).all()
    )
    active = func.count().filter(
        col(ImportJob.state).in_((JobState.queued, JobState.running, JobState.applying))
    )
    jobs = {
        name: (last, importing)
        for name, last, importing in session.exec(
            select(ImportJob.repository, func.max(ImportJob.created_at), active)
            .where(col(ImportJob.repository).in_(names))
            .group_by(col(ImportJob.repository))
        ).all()
    }
    reads = []
    for name in names:
        repository = settings.repositories[name]
        last, importing = jobs.get(name, (None, 0))
        reads.append(
            RepositoryRead(
                name=name,
                uri=make_uri(name),
                managed=repository.managed,
                watched=repository.watched,
                baseline_at=baselines.get(name),
                status=RepositoryStatus.importing if importing else RepositoryStatus.idle,
                last_import_at=last,
            )
        )
    return reads


def _known(settings: Settings, name: str) -> str:
    if name not in settings.repositories:
        raise not_found(f"no repository {name!r}")
    return name


@router.get("")
def list_repositories(session: SessionDep, settings: SettingsDep) -> list[RepositoryRead]:
    """The configured repositories by name, with their status (importing, idle) and when
    they last queued an import."""
    return _reads(session, settings, sorted(settings.repositories))


@router.get("/{name}", responses=NOT_FOUND)
def get_repository(name: str, session: SessionDep, settings: SettingsDep) -> RepositoryRead:
    return _reads(session, settings, [_known(settings, name)])[0]


# Without a body: everything.
_SCAN_ALL = RepositoryScan()


@router.post("/{name}/scan", responses=NOT_FOUND)
def scan_repository(
    name: str,
    session: SessionDep,
    settings: SettingsDep,
    body: Annotated[RepositoryScan, Body()] = _SCAN_ALL,
) -> list[ImportJobSummary]:
    """Queue folder imports for the album folders in the repository (or in ``uri``, a
    directory inside it) that are not imported or queued yet, however old: the explicit
    way to import what was there before the watcher started watching it (or in a
    repository that is not watched). Folders changed within the settle period are left
    to the watcher. Returns the queued jobs."""
    _known(settings, name)
    under = None
    if body.uri is not None:
        under = check_folder_input(body.uri, settings, ("uri",))
        if parse_uri(body.uri)[0] != name:
            raise unprocessable(("uri",), "not inside the repository", body.uri, "value_error")
    settle = timedelta(seconds=settings.watch_settle_seconds)
    folders = folders_to_import(session, settings, name, utcnow(), settle, under=under)
    jobs = queue_folders(session, settings, folders, name)
    session.commit()
    return job_summaries(session, settings, jobs)
