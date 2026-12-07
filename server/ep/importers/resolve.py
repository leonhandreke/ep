"""Resolving an incoming release to a MusicBrainz release, for every importer.

An importer describes what it found as an ``IncomingRelease`` (tracks with positions
and lengths) and asks MusicBrainz which release that is:

- ``search_release``: a release search (title, artist, track count), its hits narrowed
  down in stages:

  1. hits MusicBrainz scores at least ``MIN_SEARCH_SCORE``, with as many tracks (unless
     the caller does not count them); a title with an edition or pressing in it
     ("Midnights (3am Edition)", "X [Toshiba-EMI CP35-3017]") is searched again as a
     fallback (``search_titles``): without editions, then without trailing brackets,
     since MusicBrainz keeps both out of titles; their hits come after those of the
     full title;
  2. ordered, for each title, by what the source says (``prefer``: Bandcamp's digital,
     worldwide release, ``prefer_digital``; the year in a folder's name,
     ``prefer_year``), then the one the library has, the one whose catalog number the
     title mentions, MusicBrainz's score, the most listened to (ListenBrainz,
     ``ep.metadata.popularity``), a dated one;
  3. fetched in that order (up to ``MAX_RELEASE_LOOKUPS`` a title), the first whose
     tracks fit (``align`` and ``durations_fit``) is used: the track list decides, the
     order only between releases it fits alike.

  Candidates that are otherwise exact but do not fit raise an ``uncertain_metadata``
  issue. Nothing found is a normal outcome: the release is imported as entered;
- ``first_fitting``: the first of some releases (from a URL or barcode lookup) whose
  tracks fit;
- ``use_musicbrainz``: takes a fitting release's metadata (titles, credits, MBIDs) into
  the incoming release.

Fitting means: every incoming track has a MusicBrainz track (by tagged track MBID,
recording MBID, else disc and position), no two the same, and lengths within the
matcher's tolerance where both are known. ``align_by_title`` instead pairs tracks by
title, for inputs whose order means nothing (a playlist).

A release the user picked in the ``uncertain_metadata`` issue is used if its tracks can
be paired at all (``align_picked``): as above, else in running order (tracks 1-21 of
one disc are a vinyl's sides of 10 and 11), else by title; lengths are not compared,
since the user chose it over the warning that they do not fit.
"""

import re
import uuid
from collections import Counter
from collections.abc import Callable, Iterable

from sqlmodel import col, select

from ep.importers.fingerprints import AudioSlice, Fingerprints, as_mb_release_group
from ep.importers.framework import ImportFailed, JobContext, answer_fits, mb_credit, release_label
from ep.importers.mb_releases import is_studio_group
from ep.importers.musicbrainz import release_group_type
from ep.importers.proposal import (
    SKIP,
    UNDECIDED,
    CandidateType,
    Choice,
    IncomingRelease,
    Issue,
    IssueCandidate,
    IssueKind,
    LogLevel,
    Proposal,
    Subject,
    issue_id,
)
from ep.importers.recordings import MIN_FINGERPRINT_SCORE
from ep.matching.match import AUTO_MATCH_SCORE, DURATION_TOLERANCE_MS, text_score
from ep.matching.normalize import normalize, normalize_title, strip_edition
from ep.metadata.acoustid import AcoustIdRecording
from ep.metadata.musicbrainz import (
    MBRelease,
    MBTrack,
    MusicBrainzError,
    MusicBrainzNotFound,
    lucene_query,
    render_artist_credit,
)
from ep.models import ReleaseGroup

# MusicBrainz search hits below this relevance (0-100) are not considered.
MIN_SEARCH_SCORE = 90
# Search candidates fetched in full to compare durations (one request each), a title.
MAX_RELEASE_LOOKUPS = 6
# Candidates shown in an uncertain_metadata issue.
MAX_METADATA_CANDIDATES = 5
# Bracketed parts at the end of a title: " [Toshiba-EMI CP35-3017] (1983)".
_TRAILING_BRACKETS = re.compile(r"(?:\s*[(\[][^()\[\]]*[)\]])+\s*$")


def search_titles(title: str) -> list[str]:
    """The release titles to search for, in order: the title, then without editions
    ("(3am Edition)", "[Deluxe Edition]", " - 2011 Remaster"), then without trailing
    brackets (a pressing: "[Toshiba-EMI Black Triangle CP35-3017]")."""
    titles = [title]
    for fallback in (strip_edition(title), _TRAILING_BRACKETS.sub("", title)):
        fallback = " ".join(fallback.split())
        if fallback and fallback not in titles:
            titles.append(fallback)
    return titles


def catalog_number_in(hit: MBRelease, title: str) -> bool:
    """Whether the title mentions one of the release's catalog numbers ("CP35-3017")."""
    words = f" {normalize(title)} "
    return any(
        f" {normalize(info.catalog_number)} " in words
        for info in hit.label_info
        if info.catalog_number and normalize(info.catalog_number)
    )


def skip_release(release: IncomingRelease) -> None:
    release.target = SKIP
    for track in release.tracks:
        track.target = SKIP


def search_release(
    ctx: JobContext,
    release: IncomingRelease,
    subject: Subject,
    *,
    artist: str | None,
    track_count: bool = True,
    fits: Callable[[IncomingRelease, MBRelease], bool] | None = None,
    entered: str = "tags",
    ask: bool = True,
    prefer: ReleasePreference = lambda _: (),
) -> MBRelease | None:
    """The MusicBrainz release this one is, by search (see the module docstring), or
    None (also when the user answered "keep as entered", or skipped the release).
    Raises ``ImportFailed`` if MusicBrainz cannot be reached.

    ``artist``: the credit to search for (None: any). ``track_count``: require the
    same number of tracks. ``fits``: decides whether a fetched candidate fits (default:
    ``align`` and ``durations_fit``). ``entered``: what "as entered" is, for messages.
    ``ask``: False raises no issue (candidates that do not fit: None, logged), for a
    release already in the library. ``prefer``: what the source says of the release,
    the first order of candidates (``prefer_digital``, ``prefer_year``).
    """
    fits = fits or _fits_by_position
    titles = search_titles(release.title)
    # Stage 1: one candidate list per searched title, the full title first.
    groups: list[list[MBRelease]] = []
    seen: set[uuid.UUID] = set()
    for title in titles:
        group = [
            hit
            for hit in _search_candidates(ctx, release, title, artist, track_count)
            if hit.id not in seen
        ]
        seen.update(hit.id for hit in group)
        groups.append(group)
    # Stage 2: each list in order of preference.
    candidates = [hit for group in groups for hit in group]
    order = _preference(ctx, release, candidates, prefer)
    groups = [sorted(group, key=order, reverse=True) for group in groups]
    candidates = [hit for group in groups for hit in group]
    issue = Issue(
        id=issue_id(IssueKind.uncertain_metadata, release.key),
        kind=IssueKind.uncertain_metadata,
        message=(
            f"MusicBrainz has releases like {release_label(release)!r}, but their tracks "
            f"do not fit. Use one, or import the {entered} as entered."
        ),
        subject=subject,
        candidates=[mb_candidate(hit) for hit in candidates[:MAX_METADATA_CANDIDATES]],
        choices=[Choice.pick_candidate, Choice.keep_as_entered, Choice.skip],
    )
    answer = ctx.answers.get(issue.id) if ask else None
    if answer is not None and answer_fits(issue, answer):
        ctx.raise_issue(issue)
        match answer.choice:
            case Choice.pick_candidate:
                assert answer.candidate_id is not None
                return _lookup(ctx, answer.candidate_id)
            case Choice.skip:
                skip_release(release)
        return None
    # Stage 3: the first whose tracks fit.
    for title, group in zip(titles, groups, strict=True):
        misfits = 0
        for hit in group[:MAX_RELEASE_LOOKUPS]:
            try:
                mb_release = _lookup(ctx, hit.id)
            except MusicBrainzNotFound:
                continue
            if fits(release, mb_release):
                by = "" if title == release.title else f" (searched as {title!r})"
                passed = f"; {misfits} preferred before it do not fit" if misfits else ""
                ctx.log(
                    f"found in MusicBrainz{by}: {mb_label(mb_release)} ({mb_release.id}), "
                    f"the first of {len(group)} candidates whose tracks fit{passed}"
                )
                return mb_release
            misfits += 1
    if ask and any(group and max(hit.score or 0 for hit in group) == 100 for group in groups):
        ctx.raise_issue(issue)  # open: matching waits for the answer
        return None
    outcome = f"importing the {entered} as entered" if ask else "left as it is"
    ctx.log(f"{release_label(release)!r} not found in MusicBrainz; {outcome}")
    return None


def _search_candidates(
    ctx: JobContext,
    release: IncomingRelease,
    title: str,
    artist: str | None,
    track_count: bool,
) -> list[MBRelease]:
    """Search hits for this title worth a look (stage 1 of ``search_release``)."""
    count = len(release.tracks)
    query = lucene_query(release=title, artist=artist, tracks=str(count) if track_count else None)
    try:
        hits = ctx.musicbrainz.search_releases(query, limit=25)
    except MusicBrainzError as e:
        raise ImportFailed(f"MusicBrainz search failed: {e}") from e
    return [
        hit
        for hit in hits
        if (hit.score or 0) >= MIN_SEARCH_SCORE
        and (not track_count or sum(m.track_count for m in hit.media) == count)
    ]


# What a source says of the release it has (``search_release``'s ``prefer``): a key,
# larger first.
ReleasePreference = Callable[[MBRelease], tuple]


def prefer_digital(hit: MBRelease) -> tuple:
    """Bandcamp sells a digital release, worldwide: those first."""
    return (any(m.format == "Digital Media" for m in hit.media), hit.country == "XW")


def prefer_year(year: int | None) -> ReleasePreference:
    """A release of this year first (a folder's name says when its pressing came out)."""
    return lambda hit: (year is not None and (hit.date or "")[:4] == str(year),)


def _preference(
    ctx: JobContext,
    release: IncomingRelease,
    hits: list[MBRelease],
    prefer: ReleasePreference,
) -> Callable[[MBRelease], tuple]:
    """``search_release``'s order of candidates (stage 2): a key, larger first."""
    known = set(
        ctx.session.exec(
            select(ReleaseGroup.release_mbid).where(
                col(ReleaseGroup.release_mbid).in_([hit.id for hit in hits])
            )
        )
    )
    listeners = ctx.popularity.release_listeners(hit.id for hit in hits) or {}
    return lambda hit: (
        *prefer(hit),
        hit.id in known,
        catalog_number_in(hit, release.title),
        hit.score or 0,
        listeners.get(hit.id, 0),
        hit.date is not None,
    )


def first_fitting(
    ctx: JobContext, release: IncomingRelease, mbids: Iterable[uuid.UUID], what: str
) -> MBRelease | None:
    """The first of these releases whose tracks fit, or None (logged)."""
    for mbid in mbids:
        try:
            mb_release = _lookup(ctx, mbid)
        except MusicBrainzNotFound:
            continue
        if _fits_by_position(release, mb_release):
            ctx.log(f"found in MusicBrainz by {what}: {mb_label(mb_release)} ({mb_release.id})")
            return mb_release
        ctx.log(
            f"MusicBrainz release {mb_release.id} ({what}) does not fit the tracks of "
            f"{release_label(release)!r}",
            LogLevel.warning,
        )
    return None


def _lookup(ctx: JobContext, mbid: uuid.UUID) -> MBRelease:
    try:
        return ctx.mb_release(mbid)
    except MusicBrainzNotFound:
        raise
    except MusicBrainzError as e:
        raise ImportFailed(f"MusicBrainz lookup failed: {e}") from e


def _fits_by_position(release: IncomingRelease, mb_release: MBRelease) -> bool:
    aligned = align(release, mb_release)
    return aligned is not None and durations_fit(release, aligned)


def _mb_tracks(mb_release: MBRelease) -> list[MBTrack]:
    return [track for medium in mb_release.media for track in medium.tracks]


def track_positions(mb_release: MBRelease) -> dict[uuid.UUID, tuple[int, int]]:
    """Track MBID -> (disc, position)."""
    return {
        track.id: (medium.position or index, track.position)
        for index, medium in enumerate(mb_release.media, start=1)
        for track in medium.tracks
    }


def align(release: IncomingRelease, mb_release: MBRelease) -> dict[str, MBTrack] | None:
    """Incoming track key -> MusicBrainz track, or None if the tracks do not fit the
    release: by tagged release track MBID, else recording MBID, else disc and position."""
    mb_tracks = _mb_tracks(mb_release)
    by_id = {track.id: track for track in mb_tracks}
    recording_counts = Counter(track.recording.id for track in mb_tracks)
    by_recording = {t.recording.id: t for t in mb_tracks if recording_counts[t.recording.id] == 1}
    positions = track_positions(mb_release)
    by_position = {positions[track.id]: track for track in mb_tracks}
    aligned: dict[str, MBTrack] = {}
    for track in release.tracks:
        mb_track = (
            (by_id.get(track.mb_track_id) if track.mb_track_id else None)
            or (by_recording.get(track.mbid) if track.mbid else None)
            or by_position.get((track.disc, track.position))
        )
        if mb_track is None:
            return None
        aligned[track.key] = mb_track
    if len({t.id for t in aligned.values()}) != len(aligned):
        return None
    return aligned


def align_in_order(release: IncomingRelease, mb_release: MBRelease) -> dict[str, MBTrack] | None:
    """Incoming track key -> the MusicBrainz track at the same place in the running
    order (disc, then position; across all media), or None if the numbers of tracks
    differ or two incoming tracks have the same disc and position."""
    positions = track_positions(mb_release)
    mb_tracks = sorted(_mb_tracks(mb_release), key=lambda track: positions[track.id])
    tracks = sorted(release.tracks, key=lambda track: (track.disc, track.position))
    places = {(track.disc, track.position) for track in tracks}
    if len(tracks) != len(mb_tracks) or len(places) != len(tracks):
        return None
    return {track.key: mb_track for track, mb_track in zip(tracks, mb_tracks, strict=True)}


def align_picked(release: IncomingRelease, mb_release: MBRelease) -> dict[str, MBTrack] | None:
    """Incoming track key -> MusicBrainz track for a release the user picked, or None if
    the tracks cannot be paired: ``align``, else ``align_in_order``, else
    ``align_by_title`` if it pairs every track. Lengths are not compared."""
    aligned = align(release, mb_release)
    if aligned is None:
        aligned = align_in_order(release, mb_release)
    if aligned is None:
        by_title = align_by_title(release, mb_release, lengths=False)
        aligned = by_title if len(by_title) == len(release.tracks) else None
    return aligned


def _length_fits(length_ms: int | None, mb_track: MBTrack) -> bool:
    mb_length = mb_track.length or mb_track.recording.length
    if length_ms is None or mb_length is None:
        return True
    return abs(length_ms - mb_length) <= DURATION_TOLERANCE_MS


def durations_fit(release: IncomingRelease, aligned: dict[str, MBTrack]) -> bool:
    """Every aligned track as long as its MusicBrainz track (where both are known)."""
    return all(
        _length_fits(track.length_ms, aligned[track.key])
        for track in release.tracks
        if track.key in aligned
    )


def align_by_title(
    release: IncomingRelease, mb_release: MBRelease, *, lengths: bool = True
) -> dict[str, MBTrack]:
    """Incoming track key -> the MusicBrainz track with the same title (normalised,
    at least ``AUTO_MATCH_SCORE``) and a fitting length (``lengths``: else any); each
    track used once, best pairs first. Tracks without such a partner are left out."""
    pairs = []
    for track in release.tracks:
        ours = normalize_title(track.title)
        for mb_track in _mb_tracks(mb_release):
            if lengths and not _length_fits(track.length_ms, mb_track):
                continue
            score = max(
                text_score(ours, normalize_title(theirs))
                for theirs in (mb_track.title, mb_track.recording.title)
            )
            if score >= AUTO_MATCH_SCORE:
                pairs.append((score, track.key, mb_track))
    aligned: dict[str, MBTrack] = {}
    used: set[uuid.UUID] = set()
    for _score, key, mb_track in sorted(pairs, key=lambda p: p[0], reverse=True):
        if key not in aligned and mb_track.id not in used:
            aligned[key] = mb_track
            used.add(mb_track.id)
    return aligned


def use_musicbrainz(
    ctx: JobContext,
    proposal: Proposal,
    release: IncomingRelease,
    mb_release: MBRelease,
    aligned: dict[str, MBTrack] | None = None,
) -> bool:
    """Take the release's metadata from MusicBrainz; False (kept as entered) if the
    tracks do not fit its track list. ``aligned`` (e.g. from ``align_by_title``) must
    cover every track of ``release``; default: ``align``, or ``align_picked`` if the user
    picked this release in the release's ``uncertain_metadata`` issue."""
    if aligned is None:
        if _picked(ctx, release, mb_release):
            aligned = align_picked(release, mb_release)
            if aligned is not None and align(release, mb_release) is None:
                ctx.log(
                    f"the tracks of {release_label(release)!r} are numbered otherwise than "
                    f"on MusicBrainz release {mb_release.id}, which the user picked; paired "
                    "with its tracks in running order, else by title"
                )
        else:
            aligned = align(release, mb_release)
    if aligned is None or mb_release.release_group is None:
        ctx.log(
            f"the tracks of {release_label(release)!r} do not fit MusicBrainz release "
            f"{mb_release.id}; importing them as entered",
            LogLevel.warning,
        )
        return False
    positions = track_positions(mb_release)
    mb_group = mb_release.release_group
    release.title = mb_group.title
    release.credit = mb_credit(proposal, mb_group.artist_credit or mb_release.artist_credit)
    release.type = release_group_type(mb_group)
    release.date = mb_group.first_release_date or mb_release.date
    release.barcode = mb_release.barcode
    release.mbid, release.release_mbid = mb_group.id, mb_release.id
    release.target = UNDECIDED  # the framework matches it, by MBID or else
    for track in release.tracks:
        mb_track = aligned[track.key]
        track.disc, track.position = positions[mb_track.id]
        track.title = mb_track.title
        track.credit = mb_credit(
            proposal, mb_track.artist_credit or mb_track.recording.artist_credit
        )
        track.mbid, track.mb_track_id = mb_track.recording.id, mb_track.id
        track.isrcs = sorted({*track.isrcs, *mb_track.recording.isrcs})
    return True


def _picked(ctx: JobContext, release: IncomingRelease, mb_release: MBRelease) -> bool:
    """Whether the user answered the release's ``uncertain_metadata`` issue
    (``search_release``) by picking this MusicBrainz release."""
    answer = ctx.answers.get(issue_id(IssueKind.uncertain_metadata, release.key))
    return (
        answer is not None
        and answer.choice is Choice.pick_candidate
        and answer.candidate_id == mb_release.id
    )


def mb_label(mb_release: MBRelease) -> str:
    return f"{mb_release.title} — {render_artist_credit(mb_release.artist_credit)}"


def mb_candidate(hit: MBRelease) -> IssueCandidate:
    facts = [
        hit.date,
        hit.country,
        ", ".join(sorted({m.format for m in hit.media if m.format})) or None,
        f"{sum(m.track_count for m in hit.media)} tracks",
        hit.disambiguation or None,
    ]
    return IssueCandidate(
        type=CandidateType.musicbrainz_release,
        id=hit.id,
        title=hit.title,
        subtitle=render_artist_credit(hit.artist_credit),
        detail=" · ".join(fact for fact in facts if fact),
        score=float(hit.score or 0),
    )


def prune_artists(proposal: Proposal) -> None:
    """Drop incoming artists no credit refers to any more (replaced by MusicBrainz)."""
    used = {
        part.artist_key
        for item in [*proposal.releases, *proposal.all_tracks()]
        for part in item.credit
    }
    proposal.artists = [artist for artist in proposal.artists if artist.key in used]


def fingerprinted_release(
    ctx: JobContext,
    release: IncomingRelease,
    fingerprints: Fingerprints,
    slices: dict[str, AudioSlice],
) -> tuple[MBRelease, dict[str, MBTrack]] | None:
    """The MusicBrainz release the tracks are, by the fingerprints of their audio
    (``slices``, by track key), for an album the tags and searches did not resolve:
    AcoustID's recordings for each track (scores of at least ``MIN_FINGERPRINT_SCORE``),
    the release group most tracks are on (a studio one first on a tie), and of the
    releases of it that its recordings are on (official first, then the most popular,
    ``Popularity.release_scores``, then the oldest; at most ``MAX_RELEASE_LOOKUPS``
    fetched) the one most tracks are by their recording (ties: the first),
    the others by disc and position, with every track as long as its own
    (``durations_fit``). Each track and its MusicBrainz track; None if none fits
    (logged)."""
    recordings: dict[str, list[AcoustIdRecording]] = {}
    for track in release.tracks:
        found = fingerprints.lookup(slices.get(track.key))
        if found is None or found.problem is not None:
            continue
        matches = {
            recording.id: recording
            for result in sorted(found.results, key=lambda result: -result.score)
            if result.score >= MIN_FINGERPRINT_SCORE
            for recording in result.recordings
        }
        if matches:
            recordings[track.key] = list(matches.values())
    votes: Counter[uuid.UUID] = Counter()
    studio: set[uuid.UUID] = set()
    on_group: dict[uuid.UUID, uuid.UUID] = {}  # release group -> a recording on it
    for matches in recordings.values():
        groups = {}
        for recording in matches:
            for group in recording.releasegroups:
                groups[group.id] = group
                on_group.setdefault(group.id, recording.id)
        votes.update(groups.keys())
        studio |= {i for i, g in groups.items() if is_studio_group(as_mb_release_group(g))}
    label = release_label(release)
    if not votes:
        ctx.log(f"{label!r}: no fingerprint matches on AcoustID")
        return None
    group = min(votes, key=lambda group: (-votes[group], group not in studio))
    try:
        releases = ctx.musicbrainz.releases_of_recording(on_group[group])
    except MusicBrainzNotFound:
        releases = []
    in_group = [r for r in releases if r.release_group is not None and r.release_group.id == group]
    scores = ctx.popularity.release_scores(in_group)
    candidates = sorted(
        in_group,
        key=lambda r: (
            r.status != "Official",
            -scores.get(r.id, 0.0),
            r.date is None,
            r.date or "",
        ),
    )
    best: tuple[int, MBRelease, dict[str, MBTrack]] | None = None
    for hit in candidates[:MAX_RELEASE_LOOKUPS]:
        try:
            mb_release = _lookup(ctx, hit.id)
        except MusicBrainzNotFound:
            continue
        aligned, by_recording = _align_fingerprinted(release, mb_release, recordings)
        fits = aligned is not None and by_recording and durations_fit(release, aligned)
        if fits and aligned is not None and (best is None or by_recording > best[0]):
            best = by_recording, mb_release, aligned
    if best is None:
        ctx.log(f"{label!r}: no release its fingerprints are on fits its tracks")
        return None
    by_recording, mb_release, aligned = best
    ctx.log(
        f"found in MusicBrainz by fingerprints ({by_recording} of {len(release.tracks)} "
        f"tracks): {mb_label(mb_release)} ({mb_release.id})"
    )
    return mb_release, aligned


def _align_fingerprinted(
    release: IncomingRelease,
    mb_release: MBRelease,
    recordings: dict[str, list[AcoustIdRecording]],
) -> tuple[dict[str, MBTrack] | None, int]:
    """Incoming track key -> MusicBrainz track: by a recording the track's fingerprint
    matches, else by disc and position (None if a track has neither, or two have the
    same); and how many by their recording."""
    mb_tracks = _mb_tracks(mb_release)
    counts = Counter(track.recording.id for track in mb_tracks)
    by_recording = {t.recording.id: t for t in mb_tracks if counts[t.recording.id] == 1}
    positions = track_positions(mb_release)
    by_position = {positions[track.id]: track for track in mb_tracks}
    aligned: dict[str, MBTrack] = {}
    matched = 0
    for track in release.tracks:
        mb_track = next(
            (by_recording[r.id] for r in recordings.get(track.key, []) if r.id in by_recording),
            None,
        )
        if mb_track is not None:
            matched += 1
        else:
            mb_track = by_position.get((track.disc, track.position))
        if mb_track is None:
            return None, 0
        aligned[track.key] = mb_track
    if len({t.id for t in aligned.values()}) != len(aligned):
        return None, 0
    return aligned, matched
