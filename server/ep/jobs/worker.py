"""The import worker. Normally the API process runs it (``EP_RUN_WORKER``, ``ep.main``);
``python -m ep.jobs.worker`` runs it alone, next to an API without it. Only one may run.

Runs the Procrastinate worker for the import queue with concurrency 1 (one import at a
time: MusicBrainz is rate limited per process, and imports are I/O on the same disks)
and, in the same event loop, the watcher (``ep.jobs.watcher``). On start, jobs a
previous worker left running are queued again, and the work directories of finished
or dismissed jobs it did not get to remove are removed.

The worker is the only process that calls MusicBrainz for imports (1 request/s). On start
it also queues ``queued`` jobs whose queue entry is missing (``ep.jobs.tasks``).
"""

import asyncio
import logging

from sqlmodel import Session

from ep.db import get_engine
from ep.importers.framework import discard_stale_work
from ep.jobs.queue import IMPORT_QUEUE, app
from ep.jobs.tasks import recover_interrupted_jobs
from ep.jobs.watcher import Watcher
from ep.settings import get_settings

logger = logging.getLogger("ep.worker")


def _recover() -> None:
    with Session(get_engine()) as session:
        if recovered := recover_interrupted_jobs(session, relay=get_settings().relay):
            logger.info("queued %d interrupted import job(s) again", len(recovered))
        if removed := discard_stale_work(session, get_settings().library_dir):
            logger.info("removed the work directories of %d finished job(s)", len(removed))


async def run(*, install_signal_handlers: bool = True) -> None:
    """Recover, then run the import worker and the watcher until stopped: by SIGINT/
    SIGTERM, or (``install_signal_handlers=False``, inside the API) by cancelling."""
    await asyncio.to_thread(_recover)
    async with app.open_async():
        watcher = asyncio.create_task(Watcher(get_settings()).run(get_engine()))
        try:
            # Stops on SIGINT/SIGTERM or cancellation, letting the running job finish.
            await app.run_worker_async(
                queues=[IMPORT_QUEUE],
                concurrency=1,
                delete_jobs="successful",
                install_signal_handlers=install_signal_handlers,
            )
        finally:
            watcher.cancel()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # No line per HTTP request (retried MusicBrainz 503s included); callers log failures.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    if get_settings().relay:
        logger.warning(
            "EP_RELAY is on, but the relay runs in the API process (EP_RUN_WORKER): "
            "Bandcamp and YouTube jobs of this worker are waiting for proxy for ever"
        )
    asyncio.run(run())
