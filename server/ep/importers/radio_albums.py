"""The albums of radio tracklist entries, from MusicBrainz (NTS import).

A radio import makes a recording of each tracklist entry. ``find_albums`` (while
building) also looks for a MusicBrainz release the entry's recording is on, quietly
and only when sure; ``add_albums`` (while applying) adds each release found as a
release group with all its tracks (``ep.importers.musicbrainz.import_release``), the
entry's recording as its track. Without files such a release group is radio-only
(``ep.radio``): the library shows it under its artist, marked, and hides it from the
lists of everything else until it has a file.

Finding the MusicBrainz recording of an entry and its album: ``ep.importers.albums.
AlbumFinder``, asked with the entry's text, ISRCs, the time NTS detected it playing and
its slice of the episode (``entry_query``); how the recording is found is
``ep.importers.recordings``, which release is added ``ep.importers.mb_releases``. For
radio entries:

- the given MBID is the entry's (NTS gives one for some entries), else that of the
  library recording an earlier import of the episode matched. NTS gives some wrong
  ones (Caetano Veloso's "Cucurrucucú Paloma" as a recording credited to Alberto
  Iglesias, only on a promo compilation; Joe Hisaishi's "One Summer's Day" with the
  London Symphony Orchestra as あの夏へ, a music box arrangement on a Various Artists
  album): one whose recording does not fit the station's text is only a hint. The
  lookup goes on without it; if it finds the entry's recording, it is that one (its
  MBID replaces the given one: ``replaced_mbid``; the detail names the given one and
  why it does not fit), else the given MBID is taken as before (a translated title:
  nothing is lost), the detail saying it does not fit. A given MBID MusicBrainz does
  not know, or an entry without artist or title, is taken unchecked;
- with ``Settings.acoustid_api_key`` set, the entry's slice of the episode file is
  fingerprinted (``ep.importers.fingerprints``), each found "by fingerprint at
  <window>, score <score>". Recordings it matches that do not fit the text are not
  taken: the lookup goes on, the detail names them, and without anything else found
  the outcome is ``fingerprint_mismatch``. The episode file is asked for once, when the
  first entry is fingerprinted (the NTS importer downloads it then, while building,
  if it is not in the library yet: ``ep.importers.framework.download_early``); without
  it fingerprinting is off for the rest of the job, as when ``ffmpeg`` or ``fpcalc``
  are missing or AcoustID refuses the key or cannot be asked (no automatic retry of the
  job for it). The detail of an entry it found nothing for says so ("no match on
  AcoustID", "best score 0.62");
- an entry found as the same song on a library album from another pressing (outcome
  ``same_song``) is re-pointed to that album's recording: a new entry maps to it, one
  imported before loses its loose recording if nothing else plays it. Found on the
  job's album from another pressing, an entry imported before whose recording has the
  other MBID gets a recording of its own. A library album that is to follow another
  edition does so when applying (``add_albums``: logged as a warning, "album … now
  follows …: 4 track(s) added"); entries found on a release this job left for another
  edition get that edition's tracks (``_follow_switched``);
- a recording found without an album to add still gives the entry's track its MBID (a
  new recording has it, a library recording matched by text gains it, as with an
  album) when it is surely the entry's (``ep.importers.recordings``).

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

import uuid
from collections.abc import Callable, Collection, Iterable
from contextlib import suppress
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import exists, or_
from sqlmodel import col, select

from ep import covers
from ep.importers.albums import (
    AlbumFinder,
    EditionConflict,
    Lookup,
    follow_edition,
    library_edition_problem,
)
from ep.importers.fingerprints import AudioSlice, Fingerprints
from ep.importers.framework import Applied, Importer, JobContext, existing
from ep.importers.framework.downloads import fetch_incoming_image
from ep.importers.mb_releases import (
    credit_label,
    library_releases,
    mb_release_label,
    release_track_id,
)
from ep.importers.musicbrainz import RecordingConflict, ReleaseConflict, import_release
from ep.importers.proposal import (
    UNDECIDED,
    Choice,
    ExistingTarget,
    IncomingImage,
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
from ep.importers.recordings import RecordingQuery
from ep.metadata.acoustid import AcoustId
from ep.metadata.musicbrainz import (
    MBRelease,
    MusicBrainzError,
    cover_art_url,
    normalize_isrc,
)
from ep.models import (
    ExternalId,
    MusicBrainzLookup,
    Recording,
    ReleaseGroup,
    Track,
)
from ep.models.catalogue import EntityType
from ep.recordings import has_library_source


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
            fingerprints = Fingerprints(acoustid, lambda _: audio(), ctx.log)
            _find_albums(ctx, importer, proposal, fingerprints)
    else:
        _find_albums(ctx, importer, proposal, None)


def _find_albums(
    ctx: JobContext,
    importer: Importer,
    proposal: Proposal,
    fingerprints: Fingerprints | None,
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
                return lookup_entry(
                    finder,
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
            label=credit_label(mb_release.title, mb_release.artist_credit),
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


# The episode file, as the medium of every entry's slice (``Fingerprints``).
_EPISODE = "episode"


def entry_query(entry: IncomingRadioEpisodeTrack, track: IncomingTrack) -> RecordingQuery:
    """What is known of an entry's recording: the station's text, the track's ISRCs, how
    long NTS detected it playing, and its slice of the episode file, if timed."""
    audio = (
        AudioSlice(_EPISODE, entry.start_ms, entry.end_ms, entry.offset_is_estimate)
        if entry.start_ms is not None
        else None
    )
    return RecordingQuery(
        entry.artist_text, entry.title_text, tuple(track.isrcs), track.min_length_ms, audio
    )


def lookup_entry(
    finder: AlbumFinder,
    entry: IncomingRadioEpisodeTrack,
    track: IncomingTrack,
    mbid: uuid.UUID | None = None,
    exclude: Collection[uuid.UUID] = (),
) -> Lookup:
    """``AlbumFinder.lookup`` of the entry's recording: by ``mbid`` (the track's or its
    library recording's), else the track's MBID, if any."""
    return finder.lookup(entry_query(entry, track), mbid or track.mbid, exclude)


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
                "label": credit_label(new.title, new.artist_credit),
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
                    followed = follow_edition(ctx, edition_of, mb_release)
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
                f"album {library_group.title!r} now follows {mb_release_label(mb_release)}, "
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
