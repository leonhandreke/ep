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
  Lookups are cached for the run; an artist whose lookup fails is matched by name,
  the others are still looked up, and a warning names them (a retry looks them up).
  A track's recording MBID MusicBrainz merged into another (old Picard tags) is the
  current one before matching, if no library recording has it and the track is not on a
  release resolved to MusicBrainz (``_follow_merged_mbids``; radio entries follow theirs
  in ``ep.importers.radio_albums``). A release whose release group the library has from
  another MusicBrainz release goes into it without asking if it has all that release's
  recordings at their positions and the library album is as imported and has no files
  (``_follows_edition``, ``ep.importers.albums``: an album radio added, say): when
  applying, the album follows this release and gains the tracks it lacks. Otherwise it
  is a ``release_conflict`` issue; added to the library album, a track takes the
  recording of its track that is the same recording or surely the same song
  (``_pair_same_songs``: same work, else same title and length), the others by
  position, then like loose tracks. An issue offers its choices most
  likely first (``issue_choices``);
- ``run_job``: the job state machine. A job with open (blocking) issues stops at
  ``needs_review``; answers (``record_answers``) re-run it from the start, each stage
  consulting the answers by issue id, until nothing is open. Then it downloads and
  applies. Issues about ``optional`` tracks (radio tracklist entries), failed downloads
  and unreadable files do not block: the job applies without what they concern and
  stays in ``needs_review`` until they are answered (re-running it then adds it;
  everything else is reused). A run that a service held up (it failed with
  ``MusicBrainzUnavailable``, left lookups out for it, ``JobContext.left_out``, or has
  an open ``fetch_failed`` issue) is reported to ``retry_later``: the worker runs it
  again later by itself (``ep.jobs.tasks``);
- downloads (``_download``): cover URLs are fetched (``Importer.fetch_cover``) and
  each pending medium something needs (``Proposal.used_media``: a track not skipped, or
  the radio episode, even when no entry has a time on it) is downloaded into its own work
  directory of the job (``job_work_dir``), which survives failures and re-runs: a
  finished download is reused, a partial one is handed to the importer again (to resume
  or overwrite). A medium whose origin is already a source is not downloaded again. The
  work directory is removed when the job is done or dismissed. An importer that needs
  a medium's audio while building (radio fingerprints) downloads it then
  (``download_early``), the same way: the download stage finds it done, or raises the
  ``download_failed`` issue of a download that failed then without trying it again;
- ``apply_proposal``: writes the catalogue rows, sources and cover in the job's single
  transaction, moving downloads to their place in the managed library
  (``Importer.library_path``), then the importer's own rows (``Importer.apply``).
  Idempotent: rows are reused by MBID, sources by location. Files written while
  applying are removed again if the transaction fails.

State machine::

    queued → running → needs_review ─(review / retry)→ queued
                     → waiting_for_proxy ─(an EP client connects to the relay)→ queued
                     → applying → done ─(retry: creates nothing new)→ queued
                                → needs_review (optional tracks still open)
                     → failed ─(retry / review)→ queued
    queued, needs_review, failed ─(dismiss)→ dismissed
    queued, running, waiting_for_proxy ─(cancel)→ dismissed

An importer that is ``relayed`` (Bandcamp, YouTube) sends its web requests and yt-dlp
through the relay when it is on (``EP_RELAY``, ``ep.relay``; ``JobContext.proxy``).
Without a connected client the job is ``waiting_for_proxy`` (``WaitingForProxy``), also
when the client goes away during the run (a failed request then checks,
``JobContext.check_relay``, so it is no ``fetch_failed`` or ``download_failed`` issue).
Its work directory stays: the next run reuses finished downloads and resumes partial ones.

Jobs leave the inbox only as ``done`` or ``dismissed``. Any exception while running
makes the job ``failed`` with the error and a traceback in its log.

Issues have stable ids (``<kind>:<subject key>``). ``POST /imports/{id}/review`` stores
answers by id (and at once on the stored proposal's issues, ``Issue.answer``, so a job
queued again reads with what was answered) and re-runs the job from the start, each stage
applying the stored answer to the issue it would raise. An answer that no longer fits (its
candidate is not offered any more) is ignored and the issue asked again. An item with an
open issue is not matched further. The review, retry and dismiss endpoints lock the job
row; the worker changes a job's state only with a conditional update
(``JobContext.set_state``), so it never overwrites a cancel (``ep.api.imports``).

Non-blocking issues (``Issue.blocking`` false): an issue about an ``optional`` track, or
about an artist only optional tracks need, does not hold up the job: it applies without
those tracks (a timed one still gets its slice, without a recording). Tracks that map to
a library recording keep its credit: their incoming artists are not matched.
``IncomingTrack.external_ids`` (Deezer, ACRCloud, NTS, ...) are matched like ISRCs and
stored on the recording; ``min_length_ms`` (a radio play) drops shorter fuzzy candidates
without being taken as the recording's length. Failed downloads do not hold up a job when
something else was downloaded: the rest is applied and the job stays in ``needs_review``
(a retry adds the others; their partial downloads are kept).

Downloads: an importer only describes them (``IncomingMedium.download`` with an
``origin``); the work directory is ``.downloads/<job id>/`` in the managed repository (per medium),
the file's facts are read after downloading, and on apply it is linked (or moved) to
``Importer.library_path`` (default ``Artist/Release Group/NN Title.ext``, built by the
functions of ``paths``, which ``ep.relocate`` uses to move a file where an import would
put it now), undone if the transaction fails. At worker start the work directories of
done, dismissed or deleted jobs a stopped worker left are removed
(``discard_stale_work``). Cover URLs (``UrlCover``) are fetched before downloading, into
the work directory; a cover that cannot be fetched is logged, not an issue. A Cover Art
Archive release cover that is not there falls back on the release group's
(``fetch_image``).

A new importer: subclass ``Importer`` (``ep.importers.download.YtDlpImporter`` for one that
downloads with yt-dlp), register it in ``ep.jobs.tasks.IMPORTERS``,
describe everything as ``Proposal`` items (single-file albums: tracks with
``start_ms``/``end_ms`` on one medium; MusicBrainz credits through ``mb_credit``). Rows
outside the catalogue (radio) go in further ``Proposal`` fields and ``Importer.apply``,
which gets the recordings and sources the tracks became (``Applied``), in the apply
transaction. The proposal is the API contract of the review UI: typed models only, no
free-form JSON.
"""

from ep.importers.framework._common import mb_credit, release_label, track_label
from ep.importers.framework.apply import apply_proposal
from ep.importers.framework.context import (
    PICK_ANY,
    Applied,
    DownloadError,
    Importer,
    ImportFailed,
    JobCancelled,
    JobContext,
    WaitingForProxy,
    answer_fits,
    record_answers,
    requeue,
)
from ep.importers.framework.downloads import (
    download_early,
    fetch_image,
    fetch_incoming_image,
    sha256_file,
)
from ep.importers.framework.issues import existing
from ep.importers.framework.job import run_job
from ep.importers.framework.match import match_proposal
from ep.importers.framework.paths import discard_stale_work, discard_work, job_work_dir, safe_name
from ep.importers.proposal import IncomingArtist, credit_name
from ep.models.operations import ATTENTION, CANCELLABLE, DISMISSABLE, RETRYABLE, REVIEWABLE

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
    "WaitingForProxy",
    "answer_fits",
    "apply_proposal",
    "credit_name",
    "discard_stale_work",
    "discard_work",
    "download_early",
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
