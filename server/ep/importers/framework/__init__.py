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

from ep.importers.framework._common import credit_name, mb_credit, release_label, track_label
from ep.importers.framework.apply import apply_proposal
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
from ep.importers.framework.downloads import fetch_image, fetch_incoming_image, sha256_file
from ep.importers.framework.issues import existing
from ep.importers.framework.job import run_job
from ep.importers.framework.match import match_proposal
from ep.importers.framework.paths import discard_stale_work, discard_work, job_work_dir, safe_name
from ep.importers.proposal import IncomingArtist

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
