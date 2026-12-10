import asyncio
import contextlib
import logging
import signal
from collections.abc import AsyncGenerator

from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.exc import DataError, IntegrityError
from sqlmodel import Session

from ep import API_PREFIX
from ep.api import health, router, share
from ep.api.errors import data_error_handler, integrity_error_handler
from ep.auth import BasicAuth
from ep.relay import RELAY
from ep.settings import get_settings
from ep.subsonic import router as subsonic_router

logger = logging.getLogger("ep.main")


def operation_id(route: APIRoute) -> str:
    # The endpoint function name, e.g. "list_artists": readable names for the
    # generated Swift client.
    return route.name


def _worker_stopped(task: asyncio.Task[None]) -> None:
    """The in-process worker stopped without being cancelled (an exception, or it
    returned): log why and stop the server, rather than serve with nothing importing."""
    if task.cancelled():
        return
    if exc := task.exception():
        logger.critical("the import worker failed; stopping the server", exc_info=exc)
    else:
        logger.critical("the import worker stopped; stopping the server")
    signal.raise_signal(signal.SIGTERM)  # uvicorn shuts down as on Ctrl-C


def _release_waiting_jobs() -> None:
    from ep.db import get_engine
    from ep.jobs.tasks import release_waiting_jobs

    with Session(get_engine()) as session:
        if released := release_waiting_jobs(session, "an EP client connected"):
            logger.info("queued %d job(s) waiting for proxy again", len(released))


def _on_client_connected() -> None:
    """A client connected to the relay: queue the jobs that wait for one (a thread: the
    database layer is synchronous)."""
    task = asyncio.create_task(asyncio.to_thread(_release_waiting_jobs))
    _background.add(task)
    task.add_done_callback(_background.discard)
    task.add_done_callback(_log_failure)


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (exc := task.exception()):
        logger.error("queueing the jobs waiting for proxy failed", exc_info=exc)


_background: set[asyncio.Task[None]] = set()


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    """With ``EP_RELAY``, the relay (``ep.relay``) runs in this process. With
    ``EP_RUN_WORKER`` (the standard setup), the import worker and the watcher run in
    this process (``ep.jobs.worker``), so run one such process only; shutting down
    waits for a running import to finish. If the worker stops on its own, the server
    stops too (``_worker_stopped``)."""
    settings = get_settings()
    if settings.relay or settings.run_worker:
        # Uvicorn configures only its own loggers; the worker's, the watcher's and the
        # relay's log too.
        logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s %(message)s")
        # No line per HTTP request (retried MusicBrainz 503s included); callers log failures.
        logging.getLogger("httpx2").setLevel(logging.WARNING)
    async with contextlib.AsyncExitStack() as stack:
        if settings.relay:
            await RELAY.start()
            RELAY.on_connect = _on_client_connected
            stack.push_async_callback(RELAY.stop)
        async with _worker():
            yield


@contextlib.asynccontextmanager
async def _worker() -> AsyncGenerator[None]:
    if not get_settings().run_worker:
        yield
        return
    from ep.jobs import worker  # the queue's connection pool only when it is used

    logger.info("running the import worker and the watcher in this process")
    task = asyncio.create_task(worker.run(install_signal_handlers=False), name="ep-worker")
    task.add_done_callback(_worker_stopped)
    try:
        yield
    finally:
        task.remove_done_callback(_worker_stopped)
        task.cancel()
        # A failure was logged by ``_worker_stopped`` already.
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


app = FastAPI(title="EP", generate_unique_id_function=operation_id, lifespan=lifespan)
app.add_middleware(BasicAuth)
app.add_middleware(share.NoIndex)
app.add_exception_handler(IntegrityError, integrity_error_handler)
app.add_exception_handler(DataError, data_error_handler)
app.include_router(router, prefix=API_PREFIX)
# Container health checks keep their path.
app.include_router(health.router, include_in_schema=False)
app.include_router(subsonic_router)
app.include_router(share.page_router)
