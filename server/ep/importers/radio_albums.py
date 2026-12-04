"""The albums of radio tracklist entries, from MusicBrainz (NTS import).

A radio import makes a recording of each tracklist entry. ``find_albums`` (while
building) also looks for a MusicBrainz release the entry's recording is on, quietly
and only when sure; ``add_albums`` (while applying) adds each release found as a
release group with all its tracks (``ep.importers.musicbrainz.import_release``), the
entry's recording as its track. Without files such a release group is radio-only
(``ep.radio``): the library shows it under its artist, marked, and hides it from the
lists of everything else until it has a file.

Finding the MusicBrainz recording of an entry (``AlbumFinder``), in order (the first
that has an album wins):

1. the entry's MusicBrainz recording ID (NTS gives one for some entries), or that of
   the library recording an earlier import of the episode matched, if its recording
   (looked up once, ``AlbumFinder._given_misfit``) fits the station's text at the bar
   a fingerprint match must reach (``FINGERPRINT_FIT_SCORE``, the numbers and the
   length too). One that does not is only a hint: NTS gives some wrong ones (Caetano
   Veloso's "Cucurrucucú Paloma" as a recording credited to Alberto Iglesias, only on
   a promo compilation; Joe Hisaishi's "One Summer's Day" with the London Symphony
   Orchestra as あの夏へ, a music box arrangement on a Various Artists album). The
   lookup goes on with the steps below; if they find the entry's recording, it is
   that one (its MBID replaces the given one: ``replaced_mbid``; the detail names the
   given one and why it does not fit), else the given MBID is taken as before (a
   translated title: nothing is lost), the detail saying it does not fit. A given
   MBID MusicBrainz does not know, or an entry without artist or title, is taken
   unchecked;
2. with ``Settings.acoustid_api_key`` set, a fingerprint of its slice of the episode
   file (``SliceFingerprints``; the windows: ``ep.fingerprint``) looked up on AcoustID
   (one request, ``ep.metadata.acoustid``): the recordings of the tracks it matches
   with a score of at least ``MIN_FINGERPRINT_SCORE`` whose title and artist also fit
   the station's text, at the lower bar ``FINGERPRINT_FIT_SCORE`` (a misspelt title;
   the numbers and the length are checked as for searches), ranked as search hits
   are, by the release groups AcoustID gives (``_fingerprint_rank``: studio first),
   each found "by fingerprint at <window>, score <score>". Recordings it matches that
   do not fit the text (another artist, a translated title) are not taken: the
   lookup goes on, the detail names them, and without anything else found the outcome
   is ``fingerprint_mismatch``. The episode file is asked for once, when the
   first entry is fingerprinted (the NTS importer downloads it then, while building,
   if it is not in the library yet: ``ep.importers.framework.download_early``);
   fingerprinting is off for the rest of the job (a warning) without a file,
   ``ffmpeg`` or ``fpcalc``, once AcoustID refuses the key, or cannot be asked (after
   the client's retries: no automatic retry of the job for it). The detail of an
   entry it found nothing for says so ("no match on AcoustID", "best score 0.62");
3. its ISRC (``/isrc``): the recordings with it whose title and artist fit the
   station's text (``AUTO_MATCH_SCORE``);
4. recording searches (``_queries``), each only if the ones before found no hit that
   fits (at most seven requests for an entry nothing fits; each search is made once a
   job):

   a. title and artist, as the station wrote them;
   b. the title without a featured artist ("Principal (feat. Janet Jackson)") and any
      one of the artists (the station's "A, B" or "A & B", the featured ones, each also
      without a leading "The"): MusicBrainz credits "Mary Lattimore & Julianna Barwick"
      where NTS says "Julianna Barwick, Mary Lattimore", "Strawbs" for "The Strawbs";
   c. that title and the MusicBrainz artists that have one of the station's artist
      names as an alias or sort name (an artist search each, at most
      ``MAX_ARTIST_SEARCHES``): "Hiroshi Yoshimura" is credited as 吉村弘, which a
      recording search by artist name does not find;
   d. that title only, its hits accepted only if the artist fits on its own at least
      ``STRONG_ARTIST_SCORE``.

   A hit counts if MusicBrainz scores it at least ``MIN_SEARCH_SCORE`` and it fits the
   entry (``_fit``) whichever search found it: the same numbers in the title,
   title and artist (the credit's names, its artists' names and their aliases) fit the
   station's full text (``AUTO_MATCH_SCORE``; "Projections (Colle Remix)" is not
   "Projections"), and not much longer than the entry played (the time NTS detected it
   playing is only roughly how long it played, so a shorter recording is no reason to
   doubt it). All hits that fit (of ``SEARCH_LIMIT``) are ranked (``_rank``):
   recordings on a studio release first, by the releases the search gives with each
   hit (no extra requests: the live and bootleg recordings of a song often come first),
   then those not longer than the entry played, then the best fit, then the oldest
   studio release; the releases of at most ``MAX_SEARCH_HITS`` are looked up.

The release (``pick_release``): an official release of an Album, EP or Single release
group without secondary types other than Soundtrack (no compilations, live albums,
DJ mixes, remixes); only if there is none, an official compilation credited to one of
the recording's artists (not live, not a DJ mix: Popol Vuh's "Tantric Songs" for a
track only on compilations; never a Various Artists compilation, which would bring
every other artist's recordings and credits as radio-only rows). Albums before EPs
before singles, then the oldest release group, then its oldest release (undated
last). A release group in the library already from a MusicBrainz release keeps that
release: only it is used, if the recording is on it. So does one an earlier entry of
the job found an album of (``AlbumFinder``): one release per release group and job, not
two pressings of it beside each other.

When the album ``pick_release`` would take for a recording, were the library empty, is
another pressing of one the library (or the job) has, and the recording is not on that
one (``AlbumFinder._other_pressing``), the entry is the track of the library's (or the
job's) release that is the same song (``same_song``; the recording is looked up once
for its credit, length and works): a recording of the same work (remasters and
reissues share it; release lookups give the works of their recordings), else the same
title by one of its artists and of the same length (within ``SAME_SONG_LENGTH_MS``), or
a medley ("A / B") whose first part is the title, of the same length. A single such
track is taken: on a library album, the entry is re-pointed to its recording (outcome
``same_song``: a new entry maps to it, one imported before loses its loose recording
if nothing else plays it); on the job's album it is the entry's track (outcome
``album``; an entry imported before whose recording has the other MBID gets a recording
of its own). Several, or only ones that fit by title but not by length: nothing is
taken, the detail names them ("its track may be the same song, not surely").

When no track of the library's (or the job's) release is the same song, the recording
is only on another edition (``AlbumFinder._other_edition``). If that edition is
official, of the same release group, not live or a DJ mix, and has every recording of
the album's release at its position (``edition_problem``: no track changes), the album
follows it: the job's at once (entries found on the first release get the edition's
tracks), the library's when applying (``add_albums``: its ``release_mbid`` becomes the
edition's and ``import_release`` adds the tracks it lacks, logged as a warning, "album
… now follows …: 4 track(s) added"), but only if the library album's tracks are
exactly its release's and none has a file or link (``library_edition_problem``; checked
again when applying). Otherwise nothing is taken (outcome ``no_album``, the detail says
why).

A recording found without an album to add still gives the entry's track its MBID (a
new recording has it, a library recording matched by text gains it, as with an album)
when it is surely the entry's: given by MBID, the only one of an ISRC that fits, the
only one a fingerprint matches that fits (and MusicBrainz knows: AcoustID may name a
merged recording's old MBID), or the only search hit that fits and on an official
release that is not live or a DJ mix (``_identifies``: a song's live and DJ-mix
recordings share its title), or the only hit that is the station's exact text (title and
artist fit 100, the same numbers, ``_exact``; e.g. Phil Angotti's "World's Apart", only
on another artist's DJ mix: its MBID, no album).

The station's exact text is also taken whatever the entry played: a hit more than
``MAX_LENGTH_FACTOR`` times as long as the entry played is not taken (a remix, a
continuous mix, a long version), unless it is the only hit that is the exact text (of
several, the only one credited letter for letter, ``_literal``) and is not longer than
``MAX_EXACT_LENGTH_MS`` (``_only_exact``): the radio played a snippet ("Astro Turf",
1:09, played for 0:16), or its times are off. Long-form pieces (Brian Eno's "Thursday
Afternoon", 61 minutes, played for 0:11) stay unmatched; the text guards stay (Two Lone
Swordsmen's "Still My World (Continuous mix)" is not "Still My World", a remix is not
the original).

An MBID MusicBrainz has merged into another recording (NTS gives some old ones) is
the other's: its lookup gives the current recording (``AlbumFinder.current_mbid``),
whose MBID the releases list on their tracks. Before anything else, the MBID of each
entry not on a library album already (the station's, else that of its library
recording) is looked up once, and a merged one is replaced by the current MBID
(``_follow_merges``; logged, ``merged_mbid`` keeps the old one). Matching and the
lookup then use the current MBID; the entry's library recording that still has the old
one, made by an earlier import, gets the current one when applying (``ep.importers.
nts``), or, if a library recording has it already, is merged into that one
(``_library_duplicate``). An MBID MusicBrainz does not know, or cannot be asked about,
stays as it is.

Entries are not looked up when their recording is on a release group in the library
already (by an earlier import's match, the MBID or the ISRC); such a release group
without a cover gets the Cover Art Archive's (``IncomingRadio.library_covers``: its
release's, else its release group's, as for albums added). An entry whose found
recording is a track of the release twice takes the first. An entry whose lookup fails
(after the MusicBrainz client's retries) is left without an album, and the others are
still looked up (once MusicBrainz is down, the client tries each request once). The
episode imports with the albums found; a warning says how many entries were not looked
up, and a non-blocking ``fetch_failed`` issue about the episode keeps the job in the
inbox: a retry looks them up again (the worker also retries it later by itself,
``ep.jobs.tasks``), ``skip`` leaves them without albums.

Each entry's lookup has an outcome (``ep.models.MusicBrainzLookup``: on a library album
already, not searchable, MusicBrainz unavailable, no hits, hits rejected, a recording
without an album, only a fingerprint that contradicts the text, an album, the same song
on a library album from another pressing) and a detail
(what was found and how, or how many hits were rejected for what: score, title,
artist, numbers, duration; and how the fingerprint lookup went), logged and stored on the
episode track (``musicbrainz_lookup``, ``musicbrainz_lookup_detail``; returned with
the tracklist), so that why an entry has no album can be queried rather than run again.

A lookup that takes no recording for sure gives up: the entry stays unmatched (or keeps
the recording it has), and its outcome and detail say why. Radio does not feed the
review queue (``ep.match_review``; the user's decision: the queue is meant for album
imports). Decisions a person made on candidates earlier imports stored stay: recordings
they rejected for an entry are never taken for it (``lookup(exclude=)``); an entry they
accepted a candidate for is not looked up again, one they dismissed keeps that outcome
unless the lookup finds something (``IncomingRadioEpisodeTrack.reviewed``).

An entry imported before as a loose recording without an MBID (matched by text, or
made of the text) whose lookup finds (or whose station gives) the MBID of another
library recording is that recording (``_library_duplicate``): the loose one is merged
into it when applying (``merge_recording_id``, ``ep.recordings.merge_recordings``: its
slices, sources, playlist items, notes and links follow), unless both have files (a
library source): then, as when the loose recording has another MBID, nothing is merged,
the lookup's recording and album are not taken, and the outcome (``no_album``) says
why ("not merged: both have files").

``add_albums`` leaves out entries without a recording (waiting for an answer) and
recordings on a release group by then (matching found them there: a library recording
without the MBID or ISRC the lookup found); a release that conflicts with the library
(``ReleaseConflict``, ``RecordingConflict``: e.g. the recording is in the library
twice) is logged and left out, the rest of the import applies. Covers come from the
Cover Art Archive (fetched while building, like the show's image; the release group's
when the release has none, ``fetch_image``): a release group added gets its cover, and
so does one in the library already that the recording is a track of when it is the
album found (imported as metadata only, or by an import that could not fetch its
cover); a release group with a cover keeps it. A cover that cannot be used is a
warning.
"""

import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import exists, or_
from sqlmodel import Session, col, select

from ep import covers, fingerprint
from ep.importers.framework import Applied, Importer, JobContext, existing
from ep.importers.framework.downloads import fetch_incoming_image
from ep.importers.musicbrainz import RecordingConflict, ReleaseConflict, import_release
from ep.importers.proposal import (
    UNDECIDED,
    Choice,
    ExistingTarget,
    IncomingImage,
    IncomingMatchCandidate,
    IncomingRadioAlbum,
    IncomingRadioCover,
    IncomingRadioEpisodeTrack,
    IncomingRadioLookup,
    IncomingTrack,
    Issue,
    IssueKind,
    LogLevel,
    Proposal,
    Subject,
    SubjectType,
    issue_id,
)
from ep.matching.match import AUTO_MATCH_SCORE, DURATION_TOLERANCE_MS, numbers, text_score
from ep.matching.normalize import normalize_artist, normalize_title
from ep.metadata.acoustid import (
    INVALID_API_KEY,
    USER_KEY_REQUIRED,
    AcoustId,
    AcoustIdArtist,
    AcoustIdError,
    AcoustIdRecording,
    AcoustIdReleaseGroup,
    AcoustIdResult,
    AcoustIdUnavailable,
)
from ep.metadata.musicbrainz import (
    MBArtist,
    MBArtistCreditPart,
    MBRecording,
    MBRelease,
    MBReleaseGroup,
    MBTrack,
    MusicBrainz,
    MusicBrainzError,
    MusicBrainzNotFound,
    cover_art_url,
    lucene_query,
    normalize_isrc,
    render_artist_credit,
)
from ep.models import (
    ExternalId,
    MatchCandidateReason,
    MusicBrainzLookup,
    Recording,
    ReleaseGroup,
    Track,
)
from ep.models.catalogue import EntityType
from ep.recordings import has_library_source

# Recording search hits below this MusicBrainz score (0-100) are not considered.
MIN_SEARCH_SCORE = 90
# Hits of a recording search: all that fit are ranked (``_rank``).
SEARCH_LIMIT = 25
# Search hits (that fit) whose releases are looked at, best first (each is a request,
# and one more for the release picked).
MAX_SEARCH_HITS = 3
# A hit of a search by title only must fit the station's artist this well on its own.
STRONG_ARTIST_SCORE = 95.0
# Artists of an entry looked up by alias (an artist search each).
MAX_ARTIST_SEARCHES = 3
# A recording more than this many times as long as the entry played is not it, unless
# it is the only one that is the station's exact text (``_only_exact``) and not longer
# than ``MAX_EXACT_LENGTH_MS``.
MAX_LENGTH_FACTOR = 2
MAX_EXACT_LENGTH_MS = 20 * 60_000
# AcoustID results (fingerprint matches) below this score (0-1) are not considered.
MIN_FINGERPRINT_SCORE = 0.8
# A recording a fingerprint matches must fit the station's text at least this well
# (title and artist, as ``_fit`` scores them; text alone must reach ``AUTO_MATCH_SCORE``).
FINGERPRINT_FIT_SCORE = 60.0
# Two pressings' recordings of a song this close in length are the same song, if their
# titles fit (``same_song``).
SAME_SONG_LENGTH_MS = 15_000
# A medley's titles: "Wo bist Du… / Gesegnet Du…".
_MEDLEY = re.compile(r"\s+/\s+")
# MusicBrainz's names for missing text (as the NTS importer fills them in): not searched.
_UNKNOWN = {"[unknown]", "[untitled]"}
# Release group types, preferred first.
_PRIMARY_TYPES = ("Album", "EP", "Single")
# Secondary types a studio release can have.
_ALLOWED_SECONDARY_TYPES = {"Soundtrack"}
_COMPILATION = "Compilation"
# Secondary types of releases whose recordings are not what a radio station plays as
# the track: a recording only on such releases is not taken without an album.
_NOT_THE_PLAY = {"Live", "DJ-mix"}
# "A, B", "A & B", "A x B", "A feat. B": the artists of the station's text, each
# compared on its own too.
_ARTIST_SEPARATORS = re.compile(r",|&| x | feat\.? | ft\.? | with ", re.IGNORECASE)
# A featured artist in a title: "Principal (feat. Janet Jackson)", "Song ft. X".
_TITLE_FEATURED = re.compile(
    r"\s*[(\[]\s*(?:feat|ft|featuring)\b\.?\s*([^)\]]*)[)\]]"
    r"|\s+(?:feat|ft|featuring)\b\.?\s+([^(\[]*)",
    re.IGNORECASE,
)
# "The Strawbs": MusicBrainz knows them as "Strawbs".
_THE = re.compile(r"^the\s+", re.IGNORECASE)


def find_albums(
    ctx: JobContext,
    importer: Importer,
    proposal: Proposal,
    audio: Callable[[], Path | None] | None = None,
) -> None:
    """Set ``album`` on the radio entries whose recording is on a MusicBrainz album
    (see the module docstring); the track gains the MBID of the recording found (with
    or without an album) if it had none. ``audio``: the episode file (asked for only
    when an entry is to be fingerprinted), for AcoustID lookups when
    ``Settings.acoustid_api_key`` is set."""
    assert proposal.radio is not None
    key = ctx.settings.acoustid_api_key
    if key and audio is not None:
        user_key = ctx.settings.acoustid_user_key
        with AcoustId(key, user_key=user_key, transport=importer.transport) as acoustid:
            fingerprints = SliceFingerprints(acoustid, audio, ctx.log)
            _find_albums(ctx, importer, proposal, fingerprints)
    else:
        _find_albums(ctx, importer, proposal, None)


def _find_albums(
    ctx: JobContext,
    importer: Importer,
    proposal: Proposal,
    fingerprints: SliceFingerprints | None,
) -> None:
    assert proposal.radio is not None
    tracks = {track.key: track for track in proposal.loose_tracks}

    def library_edition(ours: MBRelease) -> str | None:
        query = select(ReleaseGroup).where(ReleaseGroup.release_mbid == ours.id)
        if (release_group := ctx.session.exec(query).first()) is None:
            return "the library has no album from it"
        return library_edition_problem(ctx.session, release_group, ours)

    finder = AlbumFinder(
        ctx.musicbrainz,
        ctx.mb_release,
        library_releases(ctx.session),
        fingerprints,
        library_edition,
    )
    _follow_merges(ctx, finder, proposal, tracks)
    errors: dict[int, MusicBrainzError | ValidationError] = {}

    def look_up(index: int, entry: IncomingRadioEpisodeTrack) -> Lookup:
        """The entry's lookup; a failure is not tried again in the job."""
        if index not in errors:
            track = tracks[entry.track_key]
            try:
                return finder.lookup(
                    entry,
                    track,
                    track.mbid or _library_mbid(ctx, track),
                    exclude=set(entry.rejected_mbids),
                )
            except (MusicBrainzError, ValidationError) as e:
                errors[index] = e
        raise errors[index]

    def looked_up(entry: IncomingRadioEpisodeTrack) -> bool:
        reviewed = entry.reviewed
        if reviewed is not None and reviewed.outcome is MusicBrainzLookup.accepted:
            return False
        return not _library_albums(ctx, tracks[entry.track_key])

    # A first pass, for the release of each album the job adds that has the most of its
    # entries' recordings (``AlbumFinder.prefer``); the lookups are remembered.
    first_pass: list[Lookup] = []
    for index, entry in enumerate(proposal.radio.entries):
        if looked_up(entry):
            with suppress(MusicBrainzError, ValidationError):
                first_pass.append(look_up(index, entry))
    finder.prefer(first_pass)

    albums = 0
    failed: list[tuple[IncomingRadioEpisodeTrack, Exception]] = []
    for index, entry in enumerate(proposal.radio.entries):
        entry.album = None
        track = tracks[entry.track_key]
        if entry.reviewed is not None and entry.reviewed.outcome is MusicBrainzLookup.accepted:
            # A person decided (``ep.match_review``): not looked up again.
            entry.lookup = entry.reviewed
            ctx.log(
                f"{entry.position}. {entry.artist_text} — {entry.title_text}: MusicBrainz "
                f"accepted by hand: {entry.reviewed.detail}"
            )
            continue
        if on_albums := _library_albums(ctx, track):
            _add_library_covers(proposal, on_albums)
            titles = ", ".join(repr(release_group.title) for release_group in on_albums)
            found = Lookup(outcome=MusicBrainzLookup.in_library, detail=f"on {titles}")
        else:
            try:
                found = look_up(index, entry)
            except (MusicBrainzError, ValidationError) as e:
                failed.append((entry, e))
                found = Lookup(outcome=MusicBrainzLookup.unavailable, detail=str(e))
            if found.replaced_mbid is not None:
                # Not the entry's: the recording found's MBID is the track's (below).
                entry.replaced_mbid = found.replaced_mbid
                if track.mbid == found.replaced_mbid:
                    track.mbid = None
        entry.lookup = IncomingRadioLookup(outcome=found.outcome, detail=found.detail)
        if (
            entry.reviewed is not None
            and found.recording is None
            and found.outcome is not MusicBrainzLookup.unavailable
        ):
            entry.lookup = entry.reviewed  # dismissed, and nothing new found
        ctx.log(
            f"{entry.position}. {entry.artist_text} — {entry.title_text}: MusicBrainz "
            f"{found.outcome.value.replace('_', ' ')}: {found.detail}"
        )
        if found.outcome is MusicBrainzLookup.in_library and track.mbid is not None:
            # The MBID's recording is on a library album: is it the entry's?
            _library_duplicate(ctx, entry, track, track.mbid)
            continue
        mb_recording, mb_release = found.recording, found.release
        if (
            mb_recording is not None
            and found.found_as is None
            and _library_duplicate(ctx, entry, track, mb_recording.id)
        ):
            continue  # not merged: neither its MBID nor its album
        if found.found_as is not None and mb_recording is not None:
            # The same song on the album the library or the job has from another pressing.
            if found.outcome is MusicBrainzLookup.same_song:
                _to_library_track(ctx, proposal, entry, track, mb_recording.id)
                continue
            _to_job_track(ctx, track, mb_recording.id)
        elif mb_recording is not None and track.mbid is None:
            track.mbid = mb_recording.id
        if mb_recording is None or mb_release is None:
            continue
        entry.album = IncomingRadioAlbum(
            release_mbid=mb_release.id,
            mb_track_id=release_track_id(mb_release, mb_recording.id),
            label=_label(mb_release.title, mb_release.artist_credit),
            cover=IncomingImage(url=cover_art_url("release", mb_release.id)),
            edition_of=found.edition_of.id if found.edition_of is not None else None,
        )
        albums += 1
    _follow_switched(ctx, proposal, finder.switched)
    covers_by_url: dict[str, IncomingImage] = {}

    def fetch(image: IncomingImage) -> IncomingImage:
        # One fetch per release (``fetch_image`` reuses the file of an earlier run).
        cover = covers_by_url.setdefault(image.url, image)
        if cover is image:
            fetch_incoming_image(ctx, importer, cover)
        return cover

    for entry in proposal.radio.entries:
        if entry.album is not None and entry.album.cover is not None:
            entry.album.cover = fetch(entry.album.cover)
    for library_cover in proposal.radio.library_covers:
        library_cover.cover = fetch(library_cover.cover)
    if albums:
        ctx.log(f"albums from MusicBrainz: {albums} of {len(proposal.radio.entries)} entries")
    if failed:
        _lookups_failed(ctx, proposal, failed)


def _follow_merges(
    ctx: JobContext,
    finder: AlbumFinder,
    proposal: Proposal,
    tracks: dict[str, IncomingTrack],
) -> None:
    """Replace each entry's MBID that MusicBrainz merged into another recording by the
    current one (see the module docstring): the station's, else its library
    recording's; not for entries a person accepted, nor those on a library album by
    it."""
    assert proposal.radio is not None
    for entry in proposal.radio.entries:
        reviewed = entry.reviewed
        if reviewed is not None and reviewed.outcome is MusicBrainzLookup.accepted:
            continue
        track = tracks[entry.track_key]
        mbid = track.mbid or _library_mbid(ctx, track)
        if mbid is None or _on_library_album(ctx, mbid):
            continue
        try:
            current = finder.current_mbid(mbid)
        except MusicBrainzError, ValidationError:
            continue  # unknown to MusicBrainz, or not asked now: the lookup tells
        if current == mbid:
            continue
        ctx.log(
            f"{entry.position}. {entry.artist_text} — {entry.title_text}: MusicBrainz "
            f"recording {mbid} is merged into {current}"
        )
        entry.merged_mbid = mbid
        track.mbid = current  # (matching comes after: it finds the current one)


def _on_library_album(ctx: JobContext, mbid: uuid.UUID) -> bool:
    """A library recording with this MBID is a track of a release group."""
    query = (
        select(Track.id)
        .join(Recording, col(Recording.id) == col(Track.recording_id))
        .where(Recording.mbid == mbid)
    )
    return ctx.session.exec(query).first() is not None


def _to_library_track(
    ctx: JobContext,
    proposal: Proposal,
    entry: IncomingRadioEpisodeTrack,
    track: IncomingTrack,
    mbid: uuid.UUID,
) -> None:
    """The entry is the library recording with this MBID, a track of the library's
    album from another pressing than the one the entry was found on: a new entry maps
    to it, one imported before is re-pointed to it (``ep.importers.nts``: its previous
    recording goes if it was radio-only and nothing else plays it)."""
    assert proposal.radio is not None and entry.lookup is not None
    recording = ctx.session.exec(select(Recording).where(Recording.mbid == mbid)).first()
    if recording is None:  # the library album lost the track (edited by hand)
        entry.lookup = IncomingRadioLookup(
            outcome=MusicBrainzLookup.no_album,
            detail=f"{entry.lookup.detail}; but no library recording has the MBID {mbid}",
        )
        ctx.log(f"{entry.position}. {entry.title_text}: {entry.lookup.detail}", LogLevel.warning)
        return
    track.target = existing(recording)
    _add_library_covers(proposal, [t.release_group for t in recording.tracks])


def _follow_switched(
    ctx: JobContext, proposal: Proposal, switched: dict[uuid.UUID, uuid.UUID]
) -> None:
    """The entries whose album is a release this job left for another edition with all
    its recordings (``AlbumFinder.switched``) get that edition's track of their
    recording."""
    assert proposal.radio is not None
    for entry in proposal.radio.entries:
        album = entry.album
        if album is None or album.release_mbid not in switched:
            continue
        release_mbid = album.release_mbid
        while release_mbid in switched:
            release_mbid = switched[release_mbid]
        old, new = ctx.mb_release(album.release_mbid), ctx.mb_release(release_mbid)
        recording = next(
            track.recording.id
            for medium in old.media
            for track in medium.tracks
            if track.id == album.mb_track_id
        )
        entry.album = album.model_copy(
            update={
                "release_mbid": new.id,
                "mb_track_id": release_track_id(new, recording),
                "label": _label(new.title, new.artist_credit),
                "cover": IncomingImage(url=cover_art_url("release", new.id)),
            }
        )


def _library_duplicate(
    ctx: JobContext,
    entry: IncomingRadioEpisodeTrack,
    track: IncomingTrack,
    mbid: uuid.UUID,
) -> bool:
    """The entry's loose recording, made by an earlier import, is not the library
    recording with the MBID the lookup found (or the station gave): the two are the
    same. Without an MBID of its own, and unless both have files (a library source), it
    is merged into that one (``merge_recording_id``, ``ep.recordings``, when applying:
    its slices, sources, playlist items and links follow, and it goes); otherwise nothing
    is done, the outcome (``no_album``) says why, and the lookup's recording is not
    taken: returns True then."""
    assert entry.lookup is not None
    if not isinstance(track.target, ExistingTarget):
        return False
    session = ctx.session
    current = session.get_one(Recording, track.target.id)
    other = session.exec(select(Recording).where(Recording.mbid == mbid)).first()
    if other is None or other.id == current.id or current.tracks:
        return False  # (one on an album is no loose duplicate)
    label = f"{entry.position}. {entry.artist_text} — {entry.title_text}"
    files = has_library_source(session, current.id) and has_library_source(session, other.id)
    # Its MBID merged into the other's (``_follow_merges``), or one that is not the
    # entry's (``replaced_mbid``), is none of its own.
    own_mbid = (
        current.mbid if current.mbid not in (entry.merged_mbid, entry.replaced_mbid) else None
    )
    if own_mbid is None and not files:
        track.target = existing(other)
        entry.merge_recording_id = current.id
        ctx.log(
            f"{label}: its recording {current.id} is the library's {other.id} "
            f"({other.title!r}, MusicBrainz {mbid}): merged into it"
        )
        return False
    why = (
        "both have files"
        if own_mbid is None
        else f"the entry's recording is MusicBrainz {own_mbid}"
    )
    ctx.log(
        f"{label}: MusicBrainz {mbid} is the library's recording {other.id}, not the entry's "
        f"{current.id}, not merged: {why}",
        LogLevel.warning,
    )
    entry.lookup = IncomingRadioLookup(
        outcome=MusicBrainzLookup.no_album,
        detail=f"{entry.lookup.detail}; the library has it as another recording "
        f"({other.id}), not merged: {why}",
    )
    if entry.reviewed is not None:
        entry.lookup = entry.reviewed  # a person decided already
    return True


def _to_job_track(ctx: JobContext, track: IncomingTrack, mbid: uuid.UUID) -> None:
    """The entry is the recording with this MBID, a track of the album the job adds
    (``add_albums``: the entry's recording is that track), the same song as the
    recording of another pressing it was found as: an entry imported before whose
    recording has another MBID gets the recording matching finds by this one."""
    track.mbid = mbid
    if isinstance(track.target, ExistingTarget):
        current = ctx.session.get_one(Recording, track.target.id)
        if current.mbid not in (None, mbid):
            track.target = UNDECIDED


def _add_library_covers(proposal: Proposal, release_groups: Iterable[ReleaseGroup]) -> None:
    """The Cover Art Archive covers to fetch for those of the library release groups
    without one (``_library_cover``)."""
    assert proposal.radio is not None
    for release_group in release_groups:
        if (cover := _library_cover(release_group)) is not None and not any(
            c.release_group_id == release_group.id for c in proposal.radio.library_covers
        ):
            proposal.radio.library_covers.append(cover)


def add_albums(
    ctx: JobContext,
    entries: Iterable[IncomingRadioEpisodeTrack],
    applied: Applied,
    library_covers: Iterable[IncomingRadioCover] = (),
) -> int:
    """Add the albums found for the entries (``find_albums``) as release groups, each
    entry's recording as its track, and the covers found for library release groups
    without one; returns how many releases were added."""
    session = ctx.session
    releases: dict[uuid.UUID, dict[uuid.UUID, Recording]] = {}
    # Releases a library album is to follow instead of the one it is from.
    editions: dict[uuid.UUID, uuid.UUID] = {}
    cover_of: dict[uuid.UUID, IncomingImage | None] = {}
    # Releases in the library already, as the release group the entry's recording is on.
    in_library: dict[uuid.UUID, ReleaseGroup] = {}
    for entry in entries:
        album = entry.album
        recording = applied.recordings.get(entry.track_key)
        if album is None or recording is None:
            continue
        if _on_release_group(ctx, recording.id):
            release_group = _album_of(ctx, recording.id, album.release_mbid)
            if release_group is not None:
                in_library[album.release_mbid] = release_group
                cover_of[album.release_mbid] = album.cover
            else:
                ctx.log(
                    f"{entry.position}. {entry.title_text}: {album.label} not added, the "
                    "recording is on another release group"
                )
            continue
        tracks = releases.setdefault(album.release_mbid, {})
        if tracks.setdefault(album.mb_track_id, recording) is not recording:
            ctx.log(
                f"{entry.position}. {entry.title_text}: another entry's recording is already "
                f"that track of {album.label}",
                LogLevel.warning,
            )
            continue
        cover_of[album.release_mbid] = album.cover
        if album.edition_of is not None:
            editions[album.release_mbid] = album.edition_of
    added = 0
    for release_mbid, prematched in releases.items():
        mb_release = ctx.mb_release(release_mbid)
        followed: tuple[ReleaseGroup, int] | None = None
        try:
            with session.begin_nested():
                if (edition_of := editions.get(release_mbid)) is not None:
                    followed = _follow_edition(ctx, edition_of, mb_release)
                release_group = import_release(
                    session, mb_release, prematched, musicbrainz=ctx.musicbrainz
                )
        except EditionConflict as e:
            ctx.log(f"album {mb_release.title!r} left as it is: {e}", LogLevel.warning)
            continue
        except (ReleaseConflict, RecordingConflict) as e:
            ctx.log(f"album {mb_release.title!r} left out: {e}", LogLevel.warning)
            continue
        if followed is not None:
            library_group, before = followed
            session.expire(library_group, ["tracks"])
            ctx.log(
                f"album {library_group.title!r} now follows {_release_label(mb_release)}, "
                f"another edition with all its tracks: "
                f"{len(library_group.tracks) - before} track(s) added",
                LogLevel.warning,
            )
        else:
            added += 1
        _cover(ctx, release_group, cover_of.get(release_mbid))
    # An album in the library already (imported without its cover, or by an import
    # that could not fetch it) gets the cover now.
    for release_mbid, release_group in in_library.items():
        if release_mbid not in releases:
            _cover(ctx, release_group, cover_of.get(release_mbid))
    for library_cover in library_covers:
        if (release_group := session.get(ReleaseGroup, library_cover.release_group_id)) is not None:
            _cover(ctx, release_group, library_cover.cover)
    return added


class EditionConflict(Exception):
    """A library album cannot follow another edition of its release (why: ``str()``)."""


def _follow_edition(
    ctx: JobContext, edition_of: uuid.UUID, edition: MBRelease
) -> tuple[ReleaseGroup, int]:
    """The library album from release ``edition_of`` follows ``edition`` (another
    edition with all its tracks): its ``release_mbid``, for ``import_release`` to add
    the tracks it lacks. Checked again (``edition_problem``, ``library_edition_problem``:
    the library may have changed since building); raises ``EditionConflict``. Returns
    the release group and how many tracks it had."""
    session = ctx.session
    query = select(ReleaseGroup).where(ReleaseGroup.release_mbid == edition_of)
    if (release_group := session.exec(query).first()) is None:
        raise EditionConflict(f"no library album is from release {edition_of} any more")
    ours = ctx.mb_release(edition_of)
    if problem := edition_problem(ours, edition) or library_edition_problem(
        session, release_group, ours
    ):
        raise EditionConflict(problem)
    before = len(release_group.tracks)
    release_group.release_mbid = edition.id
    return release_group, before


def _lookups_failed(
    ctx: JobContext,
    proposal: Proposal,
    failed: list[tuple[IncomingRadioEpisodeTrack, Exception]],
) -> None:
    """Tell of the entries whose album lookup failed: a warning, and a non-blocking
    ``fetch_failed`` issue about the episode (retry, or skip: no albums for them)."""
    assert proposal.radio is not None
    error = failed[0][1]
    positions = ", ".join(str(entry.position) for entry, _ in failed)
    what = f"{len(failed)} of {len(proposal.radio.entries)} entries"
    ctx.log(
        f"MusicBrainz album lookup failed for {what} (not looked up: {positions}): {error}",
        LogLevel.warning,
    )
    url = proposal.radio.episode.url
    issue = Issue(
        id=issue_id(IssueKind.fetch_failed, f"musicbrainz-albums|{url}"),
        kind=IssueKind.fetch_failed,
        message=(
            f"MusicBrainz could not be asked for the albums of {what} ({error}). The "
            "episode is imported without them: retry to look them up, or skip them."
        ),
        subject=Subject(type=SubjectType.radio_episode, key=url, label="MusicBrainz albums"),
        choices=[Choice.retry, Choice.skip],
        blocking=False,
    )
    if ctx.raise_issue(issue) is None:  # not skipped: worth looking up again later
        for _, e in failed:
            ctx.unavailable("the MusicBrainz album of a radio entry", e)


class AlbumFinder:
    """MusicBrainz lookups for ``find_albums``, remembered for the job.

    ``mb_release``: a release in full (``JobContext.mb_release``, which keeps it for
    applying); ``library_releases``: the library's release groups with a MusicBrainz
    ID, each with the release it is from (``pick_release``); ``fingerprints``: AcoustID
    lookups of the entries' slices (None: off); ``library_edition``: why the library's
    album from a release cannot follow another edition of it (None: it can;
    ``library_edition_problem``).

    One release per release group in a job: an album found for an entry counts, for
    the entries after it, as if the library had it (``library_releases``, ``chosen``),
    so another pressing of it is not added beside it. Which pressing: ``find_albums``
    looks every entry up twice, the first pass only to count, for each album the job
    adds, which of its releases has the most of the entries' recordings (``prefer``);
    the second, the one kept, starts from those (``restart``). Lookups are remembered
    for the job, so the second pass asks MusicBrainz and AcoustID nothing again."""

    def __init__(
        self,
        musicbrainz: MusicBrainz,
        mb_release: Callable[[uuid.UUID], MBRelease],
        library_releases: dict[uuid.UUID, uuid.UUID | None],
        fingerprints: SliceFingerprints | None = None,
        library_edition: Callable[[MBRelease], str | None] = lambda _: None,
    ) -> None:
        self.musicbrainz = musicbrainz
        self.library_edition = library_edition
        self.mb_release = mb_release
        # The library's release groups and those chosen in this job so far.
        self.library_releases = dict(library_releases)
        # Release groups not in the library whose release this job chose: group -> release.
        self.chosen: dict[uuid.UUID, uuid.UUID] = {}
        # Releases this job chose and then left for another edition with all their
        # recordings (``_other_edition``): release -> the edition.
        self.switched: dict[uuid.UUID, uuid.UUID] = {}
        self.fingerprints = fingerprints
        self.releases: dict[uuid.UUID, list[MBRelease]] = {}
        self.searches: dict[str, list[MBRecording]] = {}
        self.artist_searches: dict[str, list[MBArtist]] = {}
        self.recordings: dict[uuid.UUID, MBRecording] = {}
        self.isrcs: dict[str, list[MBRecording]] = {}
        # The library's release groups as the job started (``restart``).
        self._library_releases = dict(library_releases)

    def lookup(
        self,
        entry: IncomingRadioEpisodeTrack,
        track: IncomingTrack,
        mbid: uuid.UUID | None = None,
        exclude: Collection[uuid.UUID] = (),
    ) -> Lookup:
        """The entry's recording and its album, as far as they are found, and how the
        lookup went. ``mbid``: its recording's MBID, if known (the track's,
        or the library recording's); ``exclude``: recordings a person said the entry is
        not (never taken, nor offered). A given MBID whose recording does not fit the
        station's text is only a hint (see the module docstring, step 1)."""
        tally = _Tally(exclude=set(exclude))
        mbid = mbid or track.mbid
        if mbid in tally.exclude:
            mbid = None
        if mbid is None or (misfit := self._given_misfit(entry, track, mbid)) is None:
            return self._look_up(entry, track, mbid, tally)
        found = self._look_up(entry, track, None, tally)
        given = f"the given MBID's recording {misfit}, which does not fit the station's text"
        if found.recording is not None:
            return replace(found, detail=f"{found.detail}; not {given}", replaced_mbid=mbid)
        taken = self._look_up(entry, track, mbid, _Tally(exclude=tally.exclude))
        return replace(taken, detail=f"{taken.detail}; though {given} (then: {found.detail})")

    def _given_misfit(
        self, entry: IncomingRadioEpisodeTrack, track: IncomingTrack, mbid: uuid.UUID
    ) -> str | None:
        """The given MBID's recording, labelled with why it is not the entry, if it does
        not fit the station's text at the bar a fingerprint match must reach
        (``FINGERPRINT_FIT_SCORE``: the station may misspell a title, or name only some
        artists); None if it fits, if MusicBrainz does not know it (the lookup by MBID
        tells) or if the entry has no artist or title to compare."""
        if {entry.artist_text, entry.title_text} & _UNKNOWN:
            return None
        try:
            given = self._full(mbid)
        except MusicBrainzNotFound:
            return None
        measured = _measure(entry, given, track.min_length_ms, min_score=FINGERPRINT_FIT_SCORE)
        if measured.reason is None:
            return None
        return f"{_recording_label(given)} ({measured.reason})"

    def _look_up(
        self,
        entry: IncomingRadioEpisodeTrack,
        track: IncomingTrack,
        mbid: uuid.UUID | None,
        tally: _Tally,
    ) -> Lookup:
        """``lookup``, with the given MBID taken as it is (None: found otherwise)."""
        identified: tuple[str, MBRecording] | None = None
        fitting: dict[uuid.UUID, tuple[str, MBRecording]] = {}
        # Tracks of another pressing's album that may be the entry's song, not surely.
        unsure: Lookup | None = None
        for how, recordings, sure in self._recordings(entry, track, mbid, tally):
            for mb_recording in recordings:
                fitting.setdefault(mb_recording.id, (how, mb_recording))
                if (placed := self._place(mb_recording, how, tally)) is None:
                    continue
                if placed.release is not None:
                    return placed
                unsure = unsure or placed
            if identified is None and sure is not None:
                identified = how, sure
        if unsure is not None:
            return unsure
        if identified is not None:
            how, mb_recording = identified
            return Lookup(
                MusicBrainzLookup.no_album,
                f"{how}: {_recording_label(mb_recording)}, on no release to add{tally.note()}",
                mb_recording,
            )
        if fitting:
            hows = ", ".join(dict.fromkeys(how for how, _ in fitting.values()))
            return Lookup(
                MusicBrainzLookup.no_album,
                f"{len(fitting)} recordings fit ({hows}), none surely the entry's, the ones "
                f"tried on no release to add{tally.note()}",
            )
        if tally.fingerprint_misfits:
            # The recordings the audio is, whatever the station wrote.
            return Lookup(
                MusicBrainzLookup.fingerprint_mismatch,
                f"{tally.fingerprint_how}: {'; '.join(tally.fingerprint_misfits)}, which do "
                f"not fit the station's text; then {self._nothing(tally)}",
            )
        if not tally.requests:
            return Lookup(
                MusicBrainzLookup.not_searchable, f"unknown artist or title{tally.note()}"
            )
        outcome = MusicBrainzLookup.rejected if tally.misfits else MusicBrainzLookup.no_hits
        return Lookup(outcome, self._nothing(tally) + tally.note())

    def _place(self, mb_recording: MBRecording, how: str, tally: _Tally) -> Lookup | None:
        """The album of a recording found for the entry (``how``): the release
        ``pick_release`` takes, or, when that is another pressing of an album the
        library or the job has (``_other_pressing``), the track of that album that is the
        same song (``_same_song``); None if there is none."""
        if (pressing := self._other_pressing(mb_recording)) is not None:
            return self._same_song(mb_recording, how, *pressing, tally)
        if (release := self.release(mb_recording)) is None:
            return None
        self._choose(release)
        return Lookup(
            MusicBrainzLookup.album,
            f"{how}: {_recording_label(mb_recording)}, on "
            f"{_label(release.title, release.artist_credit)}{tally.note()}",
            mb_recording,
            release,
        )

    def _other_pressing(self, mb_recording: MBRecording) -> tuple[MBRelease, MBRelease] | None:
        """When the album ``pick_release`` would take for the recording, were the library
        empty, is a release group the library (or the job) has from another release, and
        the recording is not on that one: that release, in full, and the one the
        recording is on."""
        free = self._pick(mb_recording, {})
        if free is None or free.release_group is None:
            return None
        group = free.release_group.id
        ours = self.library_releases.get(group)
        if ours is None or ours == free.id:
            return None
        taken = self._pick(mb_recording, self.library_releases)
        if (
            taken is not None
            and taken.release_group is not None
            and taken.release_group.id == group
        ):
            return None  # on the release the library has too
        return self.mb_release(ours), free

    def _same_song(
        self,
        mb_recording: MBRecording,
        how: str,
        ours: MBRelease,
        theirs: MBRelease,
        tally: _Tally,
    ) -> Lookup | None:
        """The entry's recording is on ``theirs``, another pressing of the album the
        library or the job has from ``ours``: the track of ``ours`` that is the same song
        (``same_song``) if there is one for sure (then the entry is that track's
        recording); else nothing is taken (the detail names those that may be); if no
        track fits at all, the other edition (``_other_edition``)."""
        full = self._full(mb_recording.id)
        matches = [
            match
            for match in same_song(full, ours)
            if match.track.recording.id not in tally.exclude
        ]
        found = (
            f"{how}: {_recording_label(full)}, on {_release_label(theirs)}, another pressing "
            f"of {_release_label(ours)}"
        )
        if not matches:
            return self._other_edition(full, how, ours, theirs, found, tally)
        sure = [match for match in matches if match.sure]
        if len(sure) == 1:
            [match] = sure
            assert ours.release_group is not None
            in_library = ours.release_group.id not in self.chosen
            return Lookup(
                MusicBrainzLookup.same_song if in_library else MusicBrainzLookup.album,
                f"{found}: the same song as its track {match.number} "
                f"{match.track.title!r} ({match.how}){tally.note()}",
                match.track.recording,
                ours,
                found_as=full,
            )
        what = "several of its tracks may be" if len(matches) > 1 else "its track may be"
        return Lookup(
            MusicBrainzLookup.no_album,
            f"{found}: {what} the same song, not surely ("
            + "; ".join(f"{m.number} {m.track.title!r}: {m.how}" for m in matches)
            + f"){tally.note()}",
        )

    def _other_edition(
        self,
        mb_recording: MBRecording,
        how: str,
        ours: MBRelease,
        theirs: MBRelease,
        found: str,
        tally: _Tally,
    ) -> Lookup:
        """The entry's recording is only on ``theirs``, another edition of the album the
        library or the job has from ``ours`` (no track of it is the same song). If it
        has all of ours' recordings at their positions (``edition_problem``), the album
        is to follow it: the job's album at once (``switched``: entries found on ours
        before get its tracks), the library's when applying (``Lookup.edition_of``, and
        ``find_albums`` checks the library album: its tracks as on ours, no files).
        Otherwise nothing is taken (outcome ``no_album``, the detail says why)."""
        release = self.mb_release(theirs.id)
        problem = edition_problem(ours, release)
        assert ours.release_group is not None
        group = ours.release_group.id
        if problem is None and group not in self.chosen:
            problem = self.library_edition(ours)
        if problem is None and _has_recording(release, mb_recording.id):
            note = f"{found}: only on that edition, which has all the album's tracks"
            if group in self.chosen:
                self.library_releases[group] = self.chosen[group] = release.id
                self.switched[ours.id] = release.id
                return Lookup(
                    MusicBrainzLookup.album,
                    f"{note}; this import adds it instead{tally.note()}",
                    mb_recording,
                    release,
                )
            return Lookup(
                MusicBrainzLookup.album,
                f"{note}; the library album is to follow it{tally.note()}",
                mb_recording,
                release,
                edition_of=ours,
            )
        problem = problem or "the recording is not on it"
        return Lookup(
            MusicBrainzLookup.no_album,
            f"{found}: only on that edition, which the album does not follow: {problem}"
            f"{tally.note()}",
        )

    def prefer(self, found: Iterable[Lookup]) -> dict[uuid.UUID, uuid.UUID]:
        """The release of each release group this job adds that has the most of the
        job's recordings, from a first pass of lookups (``found``), whose albums were
        chosen entry by entry: the first entry's pressing would win. Among the
        releases of the group that ``pick_release`` could add, the one most of the
        recordings found on the group are on; ties: the first pass's, then
        ``pick_release``'s order. Then ``restart`` with these as the job's choices.
        Returns them (release group -> release)."""
        on_group: dict[uuid.UUID, dict[uuid.UUID, MBRecording]] = {}
        first: dict[uuid.UUID, uuid.UUID] = {}
        for lookup in found:
            release = lookup.release
            recording = lookup.found_as or lookup.recording
            if release is None or recording is None or release.release_group is None:
                continue
            group = release.release_group.id
            if group in self._library_releases:
                continue
            first.setdefault(group, release.id)
            on_group.setdefault(group, {})[recording.id] = recording
        preferred: dict[uuid.UUID, uuid.UUID] = {}
        for group, recordings in on_group.items():
            counts: dict[uuid.UUID, int] = {}
            releases: dict[uuid.UUID, MBRelease] = {}
            for recording in recordings.values():
                for release in self._releases_of(recording.id):
                    if release.release_group is None or release.release_group.id != group:
                        continue
                    if pick_release([release], {}, _artist_ids(recording.artist_credit)) is None:
                        continue
                    releases[release.id] = release
                    counts[release.id] = counts.get(release.id, 0) + 1
            if not counts:
                continue
            most = max(counts.values())
            best = [releases[mbid] for mbid, count in counts.items() if count == most]
            if first[group] in (release.id for release in best):
                preferred[group] = first[group]
            else:
                preferred[group] = min(best, key=_release_order).id
        self.restart(preferred)
        return preferred

    def restart(self, chosen: dict[uuid.UUID, uuid.UUID]) -> None:
        """Forget what the job chose (keeping what was looked up), and take these
        releases (release group -> release) as its choices."""
        self.library_releases = self._library_releases | chosen
        self.chosen = dict(chosen)
        self.switched = {}

    def _choose(self, release: MBRelease) -> None:
        """The release is this job's for its release group, if the library has none."""
        group = release.release_group
        if group is not None and group.id not in self.library_releases:
            self.library_releases[group.id] = release.id
            self.chosen[group.id] = release.id

    def candidate(
        self,
        hit: MBRecording,
        reason: MatchCandidateReason,
        detail: str,
        how: str,
        score: float | None,
        release: tuple[str | None, str | None, bool] | None = None,
    ) -> IncomingMatchCandidate:
        """A MusicBrainz recording as a candidate for review (a person's search,
        ``ep.match_review``; radio lookups make none), with the release
        ``pick_release`` takes among the releases known of it (no request: those a
        search gives with a hit, or looked up already), else the one that says most
        about it; ``release``: title, type and whether it would be added, when only a
        release group is known (AcoustID's)."""
        candidate = IncomingMatchCandidate(
            recording_mbid=hit.id,
            title=hit.title,
            artist_credit=render_artist_credit(hit.artist_credit),
            length_ms=hit.length,
            reason=reason,
            reason_detail=detail,
            found_by=how,
            score=round(score, 1) if score is not None else None,
        )
        if release is not None:
            candidate.release_title, candidate.release_type, candidate.release_addable = release
            return candidate
        releases = self.releases.get(hit.id) or hit.releases
        chosen = pick_release(releases, self.library_releases, _artist_ids(hit.artist_credit))
        shown = chosen or _telling_release(releases)
        if shown is not None:
            candidate.release_mbid, candidate.release_title = shown.id, shown.title
            candidate.release_date = shown.date
            if (group := shown.release_group) is not None:
                candidate.release_type = _group_type(group)
                candidate.release_date = group.first_release_date or shown.date
            candidate.release_addable = chosen is not None
        return candidate

    @staticmethod
    def _nothing(tally: _Tally) -> str:
        """What the lookups that found nothing did."""
        if not tally.misfits:
            return f"{tally.requests} lookups, no hits"
        reasons = Counter(tally.misfits.values())
        why = ", ".join(f"{reason} {count}" for reason, count in reasons.most_common())
        return f"{tally.requests} lookups, {len(tally.misfits)} recordings, none fits ({why})"

    def _recordings(
        self,
        entry: IncomingRadioEpisodeTrack,
        track: IncomingTrack,
        mbid: uuid.UUID | None,
        tally: _Tally,
    ) -> Iterator[tuple[str, list[MBRecording], MBRecording | None]]:
        """The MusicBrainz recordings the entry may be, surest first, in groups (lazily:
        each group is only looked up if the ones before have no album), each with how
        it was found and the recording it identifies even without an album, if any: the
        only one that fits, given by MBID or ISRC, or found by a search and on an
        official release that is not live or a DJ mix (other recordings of the same
        title often are). Hits that do not fit go to ``tally``."""
        if mbid is not None:
            known = MBRecording(id=mbid, title=entry.title_text)
            yield "by MBID", [known], known
            return  # the recording is known: no guessing
        played_ms = track.min_length_ms
        if self.fingerprints is not None:
            yield from self._by_fingerprint(entry, played_ms, tally)
        for isrc in track.isrcs:
            tally.requests += 1
            hits = [
                hit
                for hit in self._by_isrc(isrc)
                if tally.fit(entry, hit, played_ms, "by ISRC") is not None
            ]
            yield "by ISRC", hits, _only(hits)
        if {entry.artist_text, entry.title_text} & _UNKNOWN:
            return
        for how, query, min_artist_score in self._queries(entry, tally):
            tally.requests += 1
            how = f"search by {how}"
            found = self._search(query)
            scored = [
                (hit, score)
                for hit in found
                if (score := tally.fit(entry, hit, played_ms, how, min_artist_score)) is not None
            ]
            if not scored and (exact := _only_exact(entry, found, tally)) is not None:
                # The station's exact text, one recording: whatever the entry played.
                tally.misfits.pop(exact.id, None)
                scored = [(exact, 100.0)]
            if scored:
                scored.sort(key=lambda pair: _rank(*pair, played_ms))
                hits = [hit for hit, _ in scored]
                only = _only(hits)
                sure = only is not None and (_identifies(only) or _exact(entry, only))
                yield how, hits[:MAX_SEARCH_HITS], only if sure else None
                return

    def _by_fingerprint(
        self, entry: IncomingRadioEpisodeTrack, played_ms: int | None, tally: _Tally
    ) -> Iterator[tuple[str, list[MBRecording], MBRecording | None]]:
        """The recordings a fingerprint of the entry's slice matches on AcoustID (at
        least ``MIN_FINGERPRINT_SCORE``) that also fit the station's text, at the lower
        bar ``FINGERPRINT_FIT_SCORE``, ranked (``_fingerprint_rank``); those that do not
        fit go to ``tally.fingerprint_misfits``. The only one that fits, if MusicBrainz
        knows it (AcoustID may name a merged recording's old MBID), identifies the
        entry's recording."""
        assert self.fingerprints is not None
        found = self.fingerprints.lookup(entry)
        if found is None:
            return
        tally.fingerprint_how = found.how
        if found.problem is not None:
            tally.fingerprint_notes.append(found.problem)
            return
        tally.requests += 1
        ranked: list[tuple[tuple, MBRecording, float]] = []
        below = 0.0
        for result in found.results:
            if result.score < MIN_FINGERPRINT_SCORE:
                below = max(below, result.score)
                continue
            for recording in result.recordings:
                if recording.id in tally.exclude:
                    continue
                if (hit := _mb_recording(recording)) is None:
                    tally.fingerprint_misfits.append(
                        f"{recording.id} (score {result.score:.2f}, no title or artist on AcoustID)"
                    )
                    continue
                measured = _measure(entry, hit, played_ms, min_score=FINGERPRINT_FIT_SCORE)
                if measured.reason is not None:
                    tally.fingerprint_misfits.append(
                        f"{_recording_label(hit)} (score {result.score:.2f}, {measured.reason})"
                    )
                    continue
                score = measured.score
                rank = _fingerprint_rank(hit, recording.releasegroups, score, result, played_ms)
                ranked.append((rank, hit, result.score))
        if not ranked:
            if not tally.fingerprint_misfits:
                tally.fingerprint_notes.append(
                    f"best score {below:.2f}" if below else "no match on AcoustID"
                )
            return
        ranked.sort(key=lambda item: item[0])
        hits: dict[uuid.UUID, tuple[MBRecording, float]] = {}
        for _, hit, score in ranked:  # each once, best first
            hits.setdefault(hit.id, (hit, score))
        only = _only([hit for hit, _ in hits.values()])
        sure = only if only is not None and self._releases_of(only.id) else None
        for hit, score in list(hits.values())[:MAX_SEARCH_HITS]:
            yield f"{found.how}, score {score:.2f}", [hit], sure

    def _queries(
        self, entry: IncomingRadioEpisodeTrack, tally: _Tally
    ) -> Iterator[tuple[str, str, float]]:
        """The recording searches for the entry, in order (lazily: the first one with
        hits that fit is the last), each with what it searches by and the artist score
        a hit must reach on its own (see the module docstring)."""
        title, artist = entry.title_text, entry.artist_text
        yield "title and artist", lucene_query(recording=title, artist=artist), 0.0
        core, featured = _split_featured(title)
        artists = list(dict.fromkeys([*_artists(artist), *featured]))
        names = list(dict.fromkeys(n for a in artists for n in (a, _THE.sub("", a)) if n))
        recording = lucene_query(recording=core)
        if (core, names) != (title, [artist]):
            terms = " OR ".join(lucene_query(artist=name) for name in names)
            yield "title and each artist", f"{recording} AND ({terms})", 0.0
        if ids := self._artists_by_alias(artists[:MAX_ARTIST_SEARCHES], tally):
            terms = " OR ".join(f"arid:{id}" for id in ids)
            yield "title and artist alias", f"{recording} AND ({terms})", 0.0
        yield "title only", recording, STRONG_ARTIST_SCORE

    def _search(self, query: str) -> list[MBRecording]:
        if query not in self.searches:
            self.searches[query] = self.musicbrainz.search_recordings(query, limit=SEARCH_LIMIT)
        return self.searches[query]

    def _artists_by_alias(self, names: Sequence[str], tally: _Tally) -> list[uuid.UUID]:
        """The MusicBrainz artists that have one of these names only as an alias or sort
        name ("Hiroshi Yoshimura" for 吉村弘): an artist search finds them by it, a
        recording search by artist name does not."""
        found: list[uuid.UUID] = []
        for name in names:
            tally.requests += 1
            if name not in self.artist_searches:
                query = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
                self.artist_searches[name] = self.musicbrainz.search_artists(query, limit=10)
            ours = normalize_artist(name)
            for hit in self.artist_searches[name]:
                if normalize_artist(hit.name) == ours or hit.id in found:
                    continue  # found by name already
                others = [hit.sort_name, *(alias.name for alias in hit.aliases)]
                if any(text_score(ours, normalize_artist(o)) >= AUTO_MATCH_SCORE for o in others):
                    found.append(hit.id)
        return found

    def _releases_of(self, mbid: uuid.UUID) -> list[MBRelease]:
        if mbid not in self.releases:
            self.releases[mbid] = self.musicbrainz.releases_of_recording(mbid)
        return self.releases[mbid]

    def release(self, mb_recording: MBRecording) -> MBRelease | None:
        """The release of ``pick_release`` for the recording, fetched in full."""
        chosen = self._pick(mb_recording, self.library_releases)
        if chosen is None:
            return None
        release = self.mb_release(chosen.id)
        return release if _has_recording(release, mb_recording.id) else None

    def _pick(
        self, mb_recording: MBRecording, library_releases: dict[uuid.UUID, uuid.UUID | None]
    ) -> MBRelease | None:
        """``pick_release`` among the recording's releases."""
        mbid = mb_recording.id
        releases = self._releases_of(mbid)
        artists = _artist_ids(mb_recording.artist_credit)
        chosen = pick_release(releases, library_releases, artists)
        if chosen is None and not artists and any(map(_compilation, releases)):
            # Given by MBID: whose compilations are its artists' own needs its credit.
            artists = _artist_ids(self._full(mbid).artist_credit)
            chosen = pick_release(releases, library_releases, artists)
        return chosen

    def _by_isrc(self, isrc: str) -> list[MBRecording]:
        if isrc not in self.isrcs:
            self.isrcs[isrc] = self.musicbrainz.recordings_by_isrc(isrc)
        return self.isrcs[isrc]

    def current_mbid(self, mbid: uuid.UUID) -> uuid.UUID:
        """The MBID of the recording now: another one if MusicBrainz merged this one
        into it (a lookup of the old MBID gives the recording it was merged into)."""
        return self._full(mbid).id

    def _full(self, mbid: uuid.UUID) -> MBRecording:
        """The recording looked up (its credit, length and works), once a job."""
        if mbid not in self.recordings:
            self.recordings[mbid] = self.musicbrainz.get_recording(mbid)
        return self.recordings[mbid]


@dataclass(frozen=True)
class Lookup:
    """What ``AlbumFinder.lookup`` found: how it went (``outcome``, ``detail``: what was
    found or why nothing was), the entry's recording (None if none was found for sure),
    the release to add for it (None if it is on none ``pick_release`` takes; the
    library's release for ``same_song``)."""

    outcome: MusicBrainzLookup
    detail: str = ""
    recording: MBRecording | None = None
    release: MBRelease | None = None
    # The recording the entry was found as, when ``recording`` is the same song on the
    # album the library or the job has from another pressing (``_same_song``).
    found_as: MBRecording | None = None
    # The release the library's album is from, when ``release`` is another edition of
    # it with all its recordings, for the album to follow (``_other_edition``).
    edition_of: MBRelease | None = None
    # The given MBID, when ``recording`` is another one because the given one's
    # recording does not fit the station's text (``AlbumFinder._given_misfit``).
    replaced_mbid: uuid.UUID | None = None


@dataclass(frozen=True)
class Fingerprinted:
    """An AcoustID lookup of an entry's slice: how it was made (its windows), the
    tracks it matched, or what went wrong (``problem``: then no results)."""

    how: str
    results: list[AcoustIdResult] = field(default_factory=list)
    problem: str | None = None


class SliceFingerprints:
    """AcoustID lookups of the fingerprints of radio entries' slices of the episode
    file (``ep.fingerprint``: the windows, ``ffmpeg`` and ``fpcalc``), for a job.

    ``audio``: the episode file, asked for once, when the first entry is fingerprinted
    (it may download it: ``ep.importers.framework.download_early``); None if there is
    none. ``log``: the job's log. Fingerprinting is off for the rest of the job once
    there is no file, ``fpcalc`` or ``ffmpeg`` is missing, AcoustID refuses the key, or
    it cannot be asked (after the client's retries): each said once in the log."""

    def __init__(
        self,
        acoustid: AcoustId,
        audio: Callable[[], Path | None],
        log: Callable[[str, LogLevel], None],
    ) -> None:
        self.acoustid = acoustid
        self._audio = audio
        self._path: Path | None = None
        self._log = log
        # Why fingerprinting is off for the rest of the job (None: it is on).
        self.off: str | None = None
        self._found: dict[tuple[int, int | None, bool], Fingerprinted | None] = {}

    def lookup(self, entry: IncomingRadioEpisodeTrack) -> Fingerprinted | None:
        """The AcoustID lookup of the entry's slice (once a job); None if it has no
        time range (or fingerprinting was off before)."""
        if self.off is not None or entry.start_ms is None:
            return None
        key = (entry.start_ms, entry.end_ms, entry.offset_is_estimate)
        if key not in self._found:
            self._found[key] = self._lookup(entry)
        return self._found[key]

    def _lookup(self, entry: IncomingRadioEpisodeTrack) -> Fingerprinted | None:
        if self.off is not None or entry.start_ms is None:
            return None
        how = "by fingerprint"
        if entry.end_ms is None:
            return Fingerprinted(how, problem="no fingerprint: the slice has no end")
        windows = fingerprint.windows(entry.start_ms, entry.end_ms, entry.offset_is_estimate)
        if not windows:
            return Fingerprinted(how, problem="no fingerprint: the slice is too short")
        how = f"by fingerprint at {', '.join(map(str, windows))}"
        if self._path is None:
            self._path = self._audio()
            if self._path is None:
                return self._turn_off(how, "no episode file to fingerprint")
        try:
            prints = [fingerprint.fingerprint(self._path, window) for window in windows]
        except fingerprint.FingerprintToolMissing as e:
            return self._turn_off(how, str(e))
        except fingerprint.FingerprintError as e:
            return Fingerprinted(how, problem=f"no fingerprint: {e}")
        duration_s = max(1, round((entry.end_ms - entry.start_ms) / 1000))
        try:
            results = self.acoustid.lookup(prints, duration_s)
        except AcoustIdUnavailable as e:
            return self._turn_off(how, f"AcoustID unavailable: {e}")
        except AcoustIdError as e:
            if e.code in (INVALID_API_KEY, USER_KEY_REQUIRED):
                return self._turn_off(how, f"AcoustID refused the lookup: {e}")
            return Fingerprinted(how, problem=f"AcoustID: {e}")
        return Fingerprinted(how, results)

    def _turn_off(self, how: str, why: str) -> Fingerprinted:
        self.off = why
        self._log(f"fingerprints off for this import: {why}", LogLevel.warning)
        return Fingerprinted(how, problem=why)


@dataclass
class _Tally:
    """One lookup's requests (searches and lookups made or remembered) and the hits
    that did not fit, each with why (the first reason it was rejected). ``exclude``:
    recordings a person said the entry is not."""

    exclude: set[uuid.UUID] = field(default_factory=set)
    requests: int = 0
    misfits: dict[uuid.UUID, str] = field(default_factory=dict)
    # The fingerprint lookup: how it was made, the recordings it matched that do not fit
    # the station's text (each labelled, with its score and why), and
    # what else came of it (no match, a failure).
    fingerprint_how: str = ""
    fingerprint_misfits: list[str] = field(default_factory=list)
    fingerprint_notes: list[str] = field(default_factory=list)

    def note(self) -> str:
        """The fingerprint lookup, for a detail that is not about it ("" if none)."""
        parts = [*self.fingerprint_misfits, *self.fingerprint_notes]
        if not parts:
            return ""
        what = "; ".join(self.fingerprint_misfits)
        if self.fingerprint_misfits:
            what = f"also matches {what}, which do not fit the station's text"
        what = "; ".join([what, *self.fingerprint_notes] if what else self.fingerprint_notes)
        return f" ({self.fingerprint_how or 'fingerprint'}: {what})"

    def fit(
        self,
        entry: IncomingRadioEpisodeTrack,
        hit: MBRecording,
        played_ms: int | None,
        how: str,
        min_artist_score: float = 0.0,
    ) -> float | None:
        """``_fit``, for a hit MusicBrainz scored at least ``MIN_SEARCH_SCORE`` (ISRC
        lookups give no score) and not excluded."""
        if hit.id in self.exclude:
            self.misfits.setdefault(hit.id, "dismissed")
            return None
        measured = _measure(entry, hit, played_ms, min_artist_score)
        if hit.score is not None and hit.score < MIN_SEARCH_SCORE:
            self.misfits.setdefault(hit.id, "score")
            return None
        if measured.reason is not None:
            self.misfits.setdefault(hit.id, measured.reason)
            return None
        return measured.score


def pick_release(
    releases: Sequence[MBRelease],
    library_releases: dict[uuid.UUID, uuid.UUID | None],
    artists: Collection[uuid.UUID] = (),
) -> MBRelease | None:
    """The release to add for a recording on these releases (see the module docstring).
    ``library_releases``: MusicBrainz release group ID -> the release the library's
    release group is from; ``artists``: the MBIDs of the recording's artists, whose
    own compilations are taken when the recording is on no studio release."""

    def usable(release: MBRelease) -> bool:
        assert release.release_group is not None
        chosen = library_releases.get(release.release_group.id)
        return chosen is None or chosen == release.id

    for kind in (_studio, lambda release: _own_compilation(release, artists)):
        candidates = [release for release in releases if kind(release) and usable(release)]
        if candidates:
            return min(candidates, key=_release_order)
    return None


def _release_order(release: MBRelease) -> tuple:
    """``pick_release``'s order: by type, the release group's date, the release's."""
    group = release.release_group
    assert group is not None and group.primary_type is not None
    group_date = group.first_release_date or release.date
    return (
        _PRIMARY_TYPES.index(group.primary_type),
        group_date is None,
        group_date or "",
        str(group.id),
        release.date is None,
        release.date or "",
        str(release.id),
    )


def _studio(release: MBRelease) -> bool:
    """An official studio release: an Album, EP or Single without secondary types other
    than Soundtrack."""
    group = release.release_group
    return release.status == "Official" and group is not None and _studio_group(group)


def _studio_group(group: MBReleaseGroup) -> bool:
    return (
        group.primary_type in _PRIMARY_TYPES
        and set(group.secondary_types) <= _ALLOWED_SECONDARY_TYPES
    )


def _compilation(release: MBRelease) -> bool:
    """An official compilation: an Album, EP or Single with the secondary type
    Compilation, and none other than Soundtrack (not live, not a DJ mix)."""
    group = release.release_group
    return release.status == "Official" and group is not None and _compilation_group(group)


def _compilation_group(group: MBReleaseGroup) -> bool:
    return (
        group.primary_type in _PRIMARY_TYPES
        and _COMPILATION in group.secondary_types
        and set(group.secondary_types) <= _ALLOWED_SECONDARY_TYPES | {_COMPILATION}
    )


def _own_compilation(release: MBRelease, artists: Collection[uuid.UUID]) -> bool:
    """A compilation credited to one of these artists (the recording's): not "Various
    Artists", whose compilations would bring as many other artists' recordings."""
    group = release.release_group
    credit = release.artist_credit or (group.artist_credit if group is not None else [])
    return _compilation(release) and not _artist_ids(credit).isdisjoint(artists)


def _identifies(hit: MBRecording) -> bool:
    """Whether a search hit, the only one that fits, is the entry's recording even
    without an album: it is on an official release that is not live or a DJ mix (by
    the releases the search gives with it)."""
    return any(
        release.status == "Official"
        and release.release_group is not None
        and not _NOT_THE_PLAY & set(release.release_group.secondary_types)
        for release in hit.releases
    )


def _exact(entry: IncomingRadioEpisodeTrack, hit: MBRecording) -> bool:
    """Whether a recording's title and artist are the station's text exactly (each fits
    100, the same numbers), whatever its length."""
    measured = _measure(entry, hit, None)
    return measured.reason is None and measured.title >= 100 and measured.artist >= 100


def _literal(entry: IncomingRadioEpisodeTrack, hit: MBRecording) -> bool:
    """Whether a recording's title and artist credit are the station's text letter for
    letter (case and spacing aside)."""

    def text(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).replace("\u2019", "'")
        return " ".join(value.casefold().split())

    return text(hit.title) == text(entry.title_text) and text(
        render_artist_credit(hit.artist_credit)
    ) == text(entry.artist_text)


def _only_exact(
    entry: IncomingRadioEpisodeTrack, hits: Sequence[MBRecording], tally: _Tally
) -> MBRecording | None:
    """The hit that is the station's exact text (``_exact``), when it is the only one
    of the search's hits that is (of those MusicBrainz scores at least
    ``MIN_SEARCH_SCORE``; of several, the only one credited with the station's very text,
    ``_literal``: "The Tobacconists!" rather than "The Tobacconists"), is not excluded,
    was rejected only for being longer than the entry played, and is not longer than
    ``MAX_EXACT_LENGTH_MS`` (a long-form piece, a continuous mix): the radio played a
    snippet, or the station's times are off."""
    exact = {
        hit.id: hit
        for hit in hits
        if (hit.score is None or hit.score >= MIN_SEARCH_SCORE) and _exact(entry, hit)
    }
    if len(exact) > 1:  # the one credited with the station's very text, if only one is
        literal = [hit for hit in exact.values() if _literal(entry, hit)]
        exact = {hit.id: hit for hit in literal}
    if len(exact) != 1:  # (a rejected one counts: the other is not surely it)
        return None
    [hit] = exact.values()
    if (
        hit.id in tally.exclude
        or tally.misfits.get(hit.id) != "duration"
        or (hit.length or 0) > MAX_EXACT_LENGTH_MS
    ):
        return None
    return hit


def _only(hits: Sequence[MBRecording]) -> MBRecording | None:
    return hits[0] if len({hit.id for hit in hits}) == 1 else None


def _artist_ids(credit: Iterable[MBArtistCreditPart]) -> set[uuid.UUID]:
    return {part.artist.id for part in credit}


def _rank(hit: MBRecording, score: float, played_ms: int | None) -> tuple:
    """The order in which fitting search hits are tried (smallest first): those on a
    studio release (by the releases the search gives with each hit), then those on a
    compilation of their artists, before the others (live, bootleg, DJ-mix recordings
    of the same title, those only on other artists' compilations); then those
    not longer than the entry played; then the better fit; then the one on the oldest
    studio release (the original album rather than a later re-recording); then
    MusicBrainz's score."""
    studio = [release for release in hit.releases if _studio(release)]
    artists = _artist_ids(hit.artist_credit)
    # A search leaves out a release's credit when it is the recording's.
    own = any(
        _own_compilation(release, artists) or (_compilation(release) and not release.artist_credit)
        for release in hit.releases
    )
    longer = (
        hit.length is not None
        and played_ms is not None
        and hit.length > played_ms + DURATION_TOLERANCE_MS
    )
    dates = [release.date for release in studio if release.date]
    tier = 0 if studio else 1 if own else 2
    return (tier, longer, -score, min(dates, default="~"), -(hit.score or 0))


def _fingerprint_rank(
    hit: MBRecording,
    groups: Sequence[AcoustIdReleaseGroup],
    score: float,
    result: AcoustIdResult,
    played_ms: int | None,
) -> tuple:
    """The order in which recordings a fingerprint matches are tried, as ``_rank``
    orders search hits, by the release groups AcoustID gives with each (no release
    status): those on a studio release group, then on a compilation of their artists,
    before the others (live, DJ mixes, other artists' compilations: often a remaster's
    or a compilation's own recording of the same audio); then those not longer than the
    entry played; then the better fit; then the better AcoustID score."""
    mb_groups = [_mb_release_group(group) for group in groups]
    artists = _artist_ids(hit.artist_credit)
    own = any(
        _compilation_group(group) and not _artist_ids(group.artist_credit).isdisjoint(artists)
        for group in mb_groups
    )
    tier = 0 if any(map(_studio_group, mb_groups)) else 1 if own else 2
    longer = (
        hit.length is not None
        and played_ms is not None
        and hit.length > played_ms + DURATION_TOLERANCE_MS
    )
    return (tier, longer, -score, -result.score)


def _mb_recording(recording: AcoustIdRecording) -> MBRecording | None:
    """An AcoustID recording as MusicBrainz's (None without title or artists)."""
    if not recording.title or not recording.artists:
        return None
    return MBRecording(
        id=recording.id,
        title=recording.title,
        length=round(recording.duration * 1000) if recording.duration else None,
        artist_credit=_mb_credit(recording.artists),
    )


def _mb_release_group(group: AcoustIdReleaseGroup) -> MBReleaseGroup:
    return MBReleaseGroup(
        id=group.id,
        title=group.title,
        primary_type=group.type,
        secondary_types=group.secondarytypes,
        artist_credit=_mb_credit(group.artists),
    )


def _mb_credit(artists: Iterable[AcoustIdArtist]) -> list[MBArtistCreditPart]:
    return [
        MBArtistCreditPart(
            name=artist.name,
            joinphrase=artist.joinphrase,
            artist=MBArtist(id=artist.id, name=artist.name, sort_name=artist.name),
        )
        for artist in artists
    ]


def _fits(entry: IncomingRadioEpisodeTrack, hit: MBRecording, played_ms: int | None) -> bool:
    return _fit(entry, hit, played_ms)[0] is not None


def _fit(
    entry: IncomingRadioEpisodeTrack,
    hit: MBRecording,
    played_ms: int | None,
    min_artist_score: float = 0.0,
    min_score: float = AUTO_MATCH_SCORE,
) -> tuple[float, None] | tuple[None, str]:
    """How well a MusicBrainz recording fits the entry (``min_score``, by default
    ``AUTO_MATCH_SCORE``, to 100), or why it is not the entry (``_measure``)."""
    measured = _measure(entry, hit, played_ms, min_artist_score, min_score)
    if measured.reason is not None:
        return None, measured.reason
    return measured.score, None


@dataclass(frozen=True)
class Measured:
    """How well a MusicBrainz recording's title and artist fit a radio entry's text
    (each 0-100, and ``score``, both together), and the first reason it is not the
    entry (None: it fits)."""

    title: float
    artist: float
    score: float
    reason: str | None


def _measure(
    entry: IncomingRadioEpisodeTrack,
    hit: MBRecording,
    played_ms: int | None,
    min_artist_score: float = 0.0,
    min_score: float = AUTO_MATCH_SCORE,
) -> Measured:
    """How well a MusicBrainz recording fits the entry, and the first reason it is not
    the entry ("duration", "numbers", "title", "artist"; None: it fits): title and
    artist fit the station's text (``min_score``), the same numbers in the title, and
    not much longer than the entry played.

    ``played_ms`` (``IncomingTrack.min_length_ms``, NTS's detected duration) is only
    roughly how long the entry played: it runs about up to the next detected entry, so
    it includes talk and crossfades, and a play may be cut short. A recording shorter
    than it is therefore no reason to doubt a match; one more than ``MAX_LENGTH_FACTOR``
    times as long (plus ``DURATION_TOLERANCE_MS``) is not what was played (a continuous
    mix, a whole side). Entries with an estimated time have no ``played_ms``."""
    ours, theirs = normalize_title(entry.title_text), normalize_title(hit.title)
    title_score = text_score(ours, theirs)
    artist_score = _artist_score(entry.artist_text, hit.artist_credit)
    score = title_score * artist_score / 100
    reason: str | None = None
    if (
        hit.length is not None
        and played_ms is not None
        and hit.length > MAX_LENGTH_FACTOR * played_ms + DURATION_TOLERANCE_MS
    ):
        reason = "duration"
    elif numbers(ours) != numbers(theirs):
        reason = "numbers"
    elif artist_score < min_artist_score:
        reason = "artist"
    elif score < min_score:
        reason = "title" if title_score < artist_score else "artist"
    return Measured(title_score, artist_score, score, reason)


@dataclass(frozen=True)
class SongMatch:
    """A track of a release that may be the same song as a recording of another
    pressing (``same_song``): how, and whether surely."""

    disc: int
    track: MBTrack
    how: str
    sure: bool
    # How well the titles fit (0-100; None: by its work).
    score: float | None = None

    @property
    def number(self) -> str:
        """The track's number as printed ("3", "A1"), with its disc if not the first."""
        number = self.track.number or str(self.track.position)
        return number if self.disc == 1 else f"{self.disc}-{number}"


def edition_problem(ours: MBRelease, theirs: MBRelease) -> str | None:
    """Why an album from release ``ours`` cannot just follow ``theirs`` instead (None:
    it can): ``theirs`` must be an official release of the same release group, not live
    or a DJ mix, with every recording of ``ours`` at its position (so that no track of
    the album changes; only tracks are added)."""
    group = theirs.release_group
    if theirs.status != "Official":
        return f"it is {(theirs.status or 'of unknown status').lower()}"
    if group is None or ours.release_group is None or group.id != ours.release_group.id:
        return "it is of another release group"
    if _NOT_THE_PLAY & set(group.secondary_types):
        return "it is live or a DJ mix"
    positions = {
        (medium.position or index, track.position): track.recording.id
        for index, medium in enumerate(theirs.media, start=1)
        for track in medium.tracks
    }
    missing = [
        track
        for index, medium in enumerate(ours.media, start=1)
        for track in medium.tracks
        if positions.get((medium.position or index, track.position)) != track.recording.id
    ]
    if missing:
        return f"it lacks {len(missing)} of the album's tracks (or has them elsewhere)"
    return None


def library_edition_problem(
    session: Session, release_group: ReleaseGroup, ours: MBRelease, files: bool = False
) -> str | None:
    """Why the library album cannot follow another edition of ``ours`` (None: it can):
    its tracks must be exactly ours' (positions and MBIDs: not edited by hand) and,
    unless ``files``, none of its recordings may have a file or link (a library source:
    an album with files follows another edition only when a person says so)."""
    expected = {
        (medium.position or index, track.position, track.recording.id)
        for index, medium in enumerate(ours.media, start=1)
        for track in medium.tracks
    }
    tracks = session.exec(select(Track).where(Track.release_group_id == release_group.id)).all()
    actual = {(track.disc, track.position, track.recording.mbid) for track in tracks}
    if actual != expected:
        return "the library album's tracks are not those of its release (edited)"
    if not files and any(has_library_source(session, track.recording_id) for track in tracks):
        return "the library album has files"
    return None


def same_song(recording: MBRecording, release: MBRelease) -> list[SongMatch]:
    """The tracks of ``release`` that may be the same song as ``recording`` (looked up
    with its credit, length and works), another pressing's recording of it:

    - surely: a recording of the same work (``MBRecording.work_ids``: remasters and
      reissues of a song share its work); or the same title (``AUTO_MATCH_SCORE``, the
      same numbers) by an artist of the recording and of the same length (within
      ``SAME_SONG_LENGTH_MS``); or a medley "A / B" whose first part is the title, of
      the same length;
    - not surely: the same title (or a medley's first part) by an artist of it, but of
      another length, or of an unknown one.

    Tracks of the recording itself are left out."""
    works = recording.work_ids
    artists = _artist_ids(recording.artist_credit)
    ours = normalize_title(recording.title)
    matches: list[SongMatch] = []
    for index, medium in enumerate(release.media, start=1):
        disc = medium.position or index
        for track in medium.tracks:
            theirs = track.recording
            if theirs.id == recording.id:
                continue
            if works & theirs.work_ids:
                matches.append(SongMatch(disc, track, "a recording of the same work", True))
                continue
            credit = theirs.artist_credit or track.artist_credit or release.artist_credit
            if artists and credit and artists.isdisjoint(_artist_ids(credit)):
                continue
            length = track.length or theirs.length
            same_length = (
                recording.length is not None
                and length is not None
                and abs(recording.length - length) <= SAME_SONG_LENGTH_MS
            )
            lengths = f"{_minutes(recording.length)} and {_minutes(length)} long"
            titles = list(dict.fromkeys(normalize_title(t) for t in (track.title, theirs.title)))
            score = max(_title_score(ours, title) for title in titles)
            if score >= AUTO_MATCH_SCORE:
                how = "the same title" + (" and length" if same_length else f", {lengths}")
                matches.append(SongMatch(disc, track, how, same_length, score))
                continue
            firsts = [
                normalize_title(parts[0])
                for title in dict.fromkeys((track.title, theirs.title))
                if len(parts := _MEDLEY.split(title)) > 1
            ]
            score = max((_title_score(ours, first) for first in firsts), default=0.0)
            if score >= AUTO_MATCH_SCORE:
                how = "the first part of a medley" + (
                    ", the same length" if same_length else f", {lengths}"
                )
                matches.append(SongMatch(disc, track, how, same_length, score))
    return matches


def _title_score(ours: str, theirs: str) -> float:
    """``text_score`` of two normalised titles; 0 if their numbers differ."""
    return text_score(ours, theirs) if numbers(ours) == numbers(theirs) else 0.0


def measure(artist_text: str, title_text: str, hit: MBRecording, played_ms: int | None) -> Measured:
    """``_measure`` for a station's text (a person's search, ``ep.match_review``)."""
    entry = IncomingRadioEpisodeTrack(
        position=0, track_key="", artist_text=artist_text, title_text=title_text
    )
    return _measure(entry, hit, played_ms)


def why(
    measured: Measured, hit: MBRecording, played_ms: int | None, min_artist_score: float = 0.0
) -> str:
    """Why a hit is not the entry (``measured.reason``), for people."""
    match measured.reason:
        case "duration":
            return f"{_minutes(hit.length)} long, played about {_minutes(played_ms)}"
        case "numbers":
            return "other numbers in the title"
        case "artist" if min_artist_score and measured.artist < min_artist_score:
            return (
                f"artist fits {measured.artist:.0f} (a search by title only needs "
                f"{min_artist_score:.0f})"
            )
        case "artist":
            return f"artist fits {measured.artist:.0f}"
        case "title":
            return f"title fits {measured.title:.0f}"
        case _:
            return f"fits {measured.score:.0f}"


def _minutes(ms: int | None) -> str:
    if ms is None:
        return "?"
    seconds = round(ms / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def _group_type(group: MBReleaseGroup) -> str | None:
    """ "Album", "Album + Compilation", ..."""
    types = [t for t in (group.primary_type, *group.secondary_types) if t]
    return " + ".join(types) or None


def _telling_release(releases: Sequence[MBRelease]) -> MBRelease | None:
    """The release that says most about a recording no release is added for: the
    oldest official one, else the oldest."""
    if not releases:
        return None
    official = [release for release in releases if release.status == "Official"] or releases
    return min(official, key=lambda release: (release.date is None, release.date or ""))


def _artist_score(text: str, credit: list[MBArtistCreditPart]) -> float:
    """How well the station's artist text fits a credit: whole, or any one artist on
    either side (radio often names only some of them), by the name credited, the
    artist's name or one of its aliases (which recording searches give: "Hiroshi
    Yoshimura" for 吉村弘)."""
    queries = {normalize_artist(part) for part in [text, *_ARTIST_SEPARATORS.split(text)]}
    names = {render_artist_credit(credit)}
    for part in credit:
        names |= {part.name, part.artist.name, *(alias.name for alias in part.artist.aliases)}
    names = {normalize_artist(name) for name in names}
    return max(
        (text_score(query, name) for query in queries - {""} for name in names - {""}),
        default=0.0,
    )


def _label(title: str, credit: list[MBArtistCreditPart]) -> str:
    return f"{title} — {render_artist_credit(credit)}" if credit else title


def _release_label(release: MBRelease) -> str:
    """ "Title (2006-12-22, JP, <MBID>)"."""
    about = ", ".join(str(part) for part in (release.date, release.country, release.id) if part)
    return f"{release.title} ({about})"


def _recording_label(recording: MBRecording) -> str:
    return f"{_label(recording.title, recording.artist_credit)} ({recording.id})"


def _artists(text: str) -> list[str]:
    """The artists named in the station's text ("A, B", "A & B", ...)."""
    return [part.strip() for part in _ARTIST_SEPARATORS.split(text) if part.strip()]


def _split_featured(title: str) -> tuple[str, list[str]]:
    """The title without a featured artist, and the featured artists:
    "Principal (feat. Janet Jackson)" -> ("Principal", ["Janet Jackson"])."""
    featured = [
        artist
        for match in _TITLE_FEATURED.finditer(title)
        for artist in _artists(match.group(1) or match.group(2) or "")
    ]
    core = " ".join(_TITLE_FEATURED.sub(" ", title).split())
    return (core, featured) if core else (title, [])


def release_track_id(release: MBRelease, recording_mbid: uuid.UUID) -> uuid.UUID:
    return next(
        track.id
        for medium in release.media
        for track in medium.tracks
        if track.recording.id == recording_mbid
    )


def _has_recording(release: MBRelease, recording_mbid: uuid.UUID) -> bool:
    return any(
        track.recording.id == recording_mbid for medium in release.media for track in medium.tracks
    )


def library_releases(session: Session) -> dict[uuid.UUID, uuid.UUID | None]:
    """The library's release groups with a MusicBrainz ID: the release each is from."""
    rows = session.exec(
        select(ReleaseGroup.mbid, ReleaseGroup.release_mbid).where(
            col(ReleaseGroup.mbid).is_not(None)
        )
    ).all()
    return {mbid: release_mbid for mbid, release_mbid in rows if mbid is not None}


def _library_mbid(ctx: JobContext, track: IncomingTrack) -> uuid.UUID | None:
    """The MBID of the library recording an earlier import matched the entry to."""
    if isinstance(track.target, ExistingTarget):
        return ctx.session.get_one(Recording, track.target.id).mbid
    return None


def _library_albums(ctx: JobContext, track: IncomingTrack) -> list[ReleaseGroup]:
    """The release groups the entry's recording is on already: the recording an
    earlier import matched, else one with its MBID, else one with its ISRC (matching
    will find it)."""
    conditions = []
    if isinstance(track.target, ExistingTarget):
        conditions.append(col(Recording.id) == track.target.id)
    if track.mbid is not None:
        conditions.append(col(Recording.mbid) == track.mbid)
    isrcs = [normalize_isrc(isrc) for isrc in track.isrcs]
    if isrcs:
        conditions.append(
            exists().where(
                col(ExternalId.entity_type) == EntityType.recording,
                col(ExternalId.entity_id) == col(Recording.id),
                col(ExternalId.scheme) == "isrc",
                col(ExternalId.value).in_(isrcs),
            )
        )
    for condition in conditions:
        release_groups = ctx.session.exec(
            select(ReleaseGroup)
            .join(Track, col(Track.release_group_id) == col(ReleaseGroup.id))
            .join(Recording, col(Recording.id) == col(Track.recording_id))
            .where(condition)
            .distinct()
        ).all()
        if release_groups:
            return list(release_groups)
    return []


def _library_cover(release_group: ReleaseGroup) -> IncomingRadioCover | None:
    """The Cover Art Archive cover to fetch for a library release group without one:
    its release's (``fetch_image`` falls back on the release group's), else, without a
    release, its release group's; None if it has a cover or no MusicBrainz ID."""
    if release_group.cover_uri is not None:
        return None
    if release_group.release_mbid is not None:
        url = cover_art_url("release", release_group.release_mbid)
    elif release_group.mbid is not None:
        url = cover_art_url("release-group", release_group.mbid)
    else:
        return None
    return IncomingRadioCover(
        release_group_id=release_group.id,
        label=release_group.title,
        cover=IncomingImage(url=url),
    )


def _on_release_group(ctx: JobContext, recording_id: uuid.UUID) -> bool:
    on_album = select(Track.id).where(Track.recording_id == recording_id)
    return ctx.session.exec(on_album).first() is not None


def _album_of(
    ctx: JobContext, recording_id: uuid.UUID, release_mbid: uuid.UUID
) -> ReleaseGroup | None:
    """The release group of the release (or of its MusicBrainz release group) that the
    recording is a track of, if any."""
    group = ctx.mb_release(release_mbid).release_group
    same = col(ReleaseGroup.release_mbid) == release_mbid
    if group is not None:
        same = or_(same, col(ReleaseGroup.mbid) == group.id)
    return ctx.session.exec(
        select(ReleaseGroup)
        .join(Track, col(Track.release_group_id) == col(ReleaseGroup.id))
        .where(col(Track.recording_id) == recording_id, same)
    ).first()


def _cover(ctx: JobContext, release_group: ReleaseGroup, image: IncomingImage | None) -> None:
    """The release's Cover Art Archive cover, for a release group without one; a
    warning if it has none and the cover cannot be used."""
    if release_group.cover_uri or image is None:
        return
    if image.path is None:
        ctx.log(
            f"cover of {release_group.title!r} not used: it could not be fetched", LogLevel.warning
        )
        return
    try:
        data = ctx.local_path(image.path).read_bytes()
        covers.set_release_group_cover(release_group, data, ctx.settings)
    except (OSError, ValueError) as e:
        ctx.log(f"cover of {release_group.title!r} not used: {e}", LogLevel.warning)
        return
    written = covers.cover_file(release_group.cover_uri or "", ctx.settings)
    if written is not None:
        ctx.rollback_actions.append(lambda: written.unlink(missing_ok=True))
