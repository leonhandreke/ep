"""The review queue of radio entries' MusicBrainz near misses (docs/plans/match-review-queue.md).

The MusicBrainz lookup of a radio entry (``ep.importers.radio_albums.AlbumFinder``)
takes a recording only when it is sure. When it takes none but had plausible hits, it
keeps up to ``MAX_CANDIDATES`` of them (``Lookup.candidates``): recordings that fit but
are not surely the entry's (several fit; the only one is on live or DJ-mix releases
only), tracks of an album the library has from another pressing that may be the same
song, recordings the slice's fingerprint matches whose text does not fit, and hits
that fit the station's text almost (``CANDIDATE_SCORE``) or were rejected for their
length, numbers or MusicBrainz score. The NTS importer stores them on the episode track
(``store_candidates``): ``match_candidate`` rows, ``open`` until a person decides. An
entry with open candidates is in the queue (``GET /match-review``).

A person

- accepts one (``accept``): the entry gets that recording, as an automatic match would
  have it. A MusicBrainz recording: the library's recording with its MBID if there is
  one (the entry is re-pointed to it), else the entry's recording if it has no MBID
  (it gains it), else a new one; then, unless only the MBID is wanted, the release
  ``pick_release`` takes for it is added as a release group with all its tracks
  (``import_release``, the recording prematched; radio-only until it has files,
  ``ep.radio``), if the recording is on no release group yet, and the caller adds its
  cover (``ep.covers.add_release_front_cover``). A conflict with the library
  (``ReleaseConflict``, ``RecordingConflict``) is an ``AcceptConflict`` and changes
  nothing. A library recording or track (``recording_id``, ``track_id``): the entry is
  re-pointed to it (``ep.radio.change_episode_track``, which also deletes the entry's
  previous recording if it was radio-only and nothing else plays it). The lookup
  outcome becomes ``accepted``; the other open candidates go;
- rejects them all (``reject``): they become ``rejected`` and the outcome
  ``dismissed``;
- searches (``search``): a MusicBrainz recording search for free text, its hits
  scored against the station's text (``radio_albums.measure``) and stored as open
  candidates (reason ``searched``) before the others, to accept like any.

Imports again (``ep.importers.nts``) keep the decisions: an ``accepted`` entry is not
looked up again (its outcome stays); rejected recordings are never taken nor offered for
the entry again (``rejected_mbids``), and a ``dismissed`` entry stays so unless a
lookup finds something new. An entry whose text changed (the station's tracklist
changed under its position) loses its candidates (``clear_candidates``).
"""

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlalchemy import ColumnElement, exists
from sqlmodel import Session, col, func, select

from ep.importers.musicbrainz import (
    RecordingConflict,
    ReleaseConflict,
    import_recording,
    import_release,
)
from ep.importers.proposal import IncomingMatchCandidate, IncomingRadioLookup
from ep.importers.radio_albums import (
    AlbumFinder,
    library_releases,
    measure,
    release_track_id,
    why,
)
from ep.metadata.musicbrainz import (
    MBRecording,
    MBRelease,
    MusicBrainz,
    escape_lucene,
    render_artist_credit,
)
from ep.models import (
    MatchCandidate,
    MatchCandidateReason,
    MatchCandidateState,
    MusicBrainzLookup,
    RadioEpisodeTrack,
    Recording,
    ReleaseGroup,
    Track,
)
from ep.radio import change_episode_track

# Hits of a person's search.
SEARCH_LIMIT = 10


class AcceptConflict(Exception):
    """Accepting the candidate conflicts with the library (the album cannot be added as
    it is): nothing was changed."""


class NotOpen(ValueError):
    """The candidate is not an open candidate of the entry."""


@dataclass(frozen=True)
class Accepted:
    """What accepting added: the release and its release group (None if no album was
    added), for the caller to add its cover after committing."""

    release: MBRelease | None = None
    release_group: ReleaseGroup | None = None


# The importer's side


def reviewed(track: RadioEpisodeTrack) -> IncomingRadioLookup | None:
    """A person's decision on the entry's candidates, as its stored outcome (None if
    there is none)."""
    if track.musicbrainz_lookup in (MusicBrainzLookup.accepted, MusicBrainzLookup.dismissed):
        return IncomingRadioLookup(
            outcome=track.musicbrainz_lookup, detail=track.musicbrainz_lookup_detail
        )
    return None


def rejected_mbids(track: RadioEpisodeTrack) -> list[uuid.UUID]:
    """The MusicBrainz recordings a person said the entry is not."""
    return [
        candidate.recording_mbid
        for candidate in track.candidates
        if candidate.state is MatchCandidateState.rejected and candidate.recording_mbid
    ]


def clear_candidates(track: RadioEpisodeTrack) -> None:
    """Forget every candidate of the entry, decided or not."""
    track.candidates.clear()


def store_candidates(track: RadioEpisodeTrack, incoming: Iterable[IncomingMatchCandidate]) -> None:
    """The candidates of a lookup replace the entry's open ones (decided ones stay, and
    are not offered again)."""
    _replace(track, incoming, reopen=False, replaced=lambda _: True)


def _key(
    candidate: MatchCandidate | IncomingMatchCandidate,
) -> tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]:
    return candidate.recording_mbid, candidate.recording_id, candidate.track_id


def _replace(
    track: RadioEpisodeTrack,
    incoming: Iterable[IncomingMatchCandidate],
    *,
    reopen: bool,
    replaced: Callable[[MatchCandidate], bool],
) -> None:
    """Put ``incoming`` first among the entry's open candidates, in order: a candidate
    the entry has already is updated (a decided one only if ``reopen``), the others are
    added; the open ones not among them go if ``replaced`` says so, the rest follow."""
    by_key = {_key(candidate): candidate for candidate in track.candidates}
    first: list[MatchCandidate] = []
    for item in incoming:
        candidate = by_key.get(_key(item))
        if candidate is not None and (
            any(c is candidate for c in first)
            or (candidate.state is not MatchCandidateState.open and not reopen)
        ):
            continue
        fields = item.model_dump()
        if candidate is None:
            candidate = MatchCandidate(episode_track_id=track.id, **fields)
            track.candidates.append(candidate)
        else:
            candidate.sqlmodel_update(fields)
            candidate.state = MatchCandidateState.open
        first.append(candidate)
    chosen = {id(candidate) for candidate in first}
    rest = []
    for candidate in list(track.candidates):
        if candidate.state is not MatchCandidateState.open or id(candidate) in chosen:
            continue
        if replaced(candidate):
            track.candidates.remove(candidate)
        else:
            rest.append(candidate)
    for rank, candidate in enumerate([*first, *rest]):
        candidate.rank = rank


def open_candidates(track: RadioEpisodeTrack) -> list[MatchCandidate]:
    return [c for c in track.candidates if c.state is MatchCandidateState.open]


# The queue


def in_review() -> ColumnElement[bool]:
    """SQL: the episode track (``RadioEpisodeTrack``) has open candidates."""
    return exists().where(
        col(MatchCandidate.episode_track_id) == col(RadioEpisodeTrack.id),
        col(MatchCandidate.state) == MatchCandidateState.open,
    )


def review_count(session: Session) -> int:
    """How many radio entries have open candidates."""
    entries = func.count(func.distinct(col(MatchCandidate.episode_track_id)))
    query = select(entries).where(col(MatchCandidate.state) == MatchCandidateState.open)
    return session.exec(query).one()


# A person's decisions


def accept(
    session: Session,
    musicbrainz: MusicBrainz,
    track: RadioEpisodeTrack,
    candidate_id: uuid.UUID,
    album: bool = True,
) -> Accepted:
    """The entry is the candidate's recording (see the module docstring); ``album``:
    also add the album the recording is on (as an automatic match does), else only its
    MBID. Raises ``NotOpen``, ``AcceptConflict`` and the MusicBrainz client's errors.
    Flushes; the caller commits (and adds the cover)."""
    candidate = _open_candidate(track, candidate_id)
    accepted = Accepted()
    if candidate.recording_mbid is None:
        recording_id = candidate.recording_id
        if recording_id is None and candidate.track_id is not None:
            recording_id = session.get_one(Track, candidate.track_id).recording_id
        if recording_id is None:
            raise NotOpen(f"candidate {candidate.id} names no recording")
        change_episode_track(session, track, recording_id)
        what = "in the library"
    else:
        accepted, what = _accept_musicbrainz(session, musicbrainz, track, candidate, album)
    candidate.state = MatchCandidateState.accepted
    for other in open_candidates(track):
        track.candidates.remove(other)
    track.musicbrainz_lookup = MusicBrainzLookup.accepted
    track.musicbrainz_lookup_detail = (
        f"by hand ({candidate.found_by or candidate.reason.value}): "
        f"{_candidate_label(candidate)}, {what}"
    )
    session.flush()
    return accepted


def _accept_musicbrainz(
    session: Session,
    musicbrainz: MusicBrainz,
    track: RadioEpisodeTrack,
    candidate: MatchCandidate,
    album: bool,
) -> tuple[Accepted, str]:
    mbid = candidate.recording_mbid
    assert mbid is not None
    # Without its credit, as for an entry given by MBID: the album lookup asks for it
    # only when it needs it (compilations), a new recording below.
    mb_recording = MBRecording(id=mbid, title=candidate.title, length=candidate.length_ms)
    target = session.exec(select(Recording).where(Recording.mbid == mbid)).first()
    current = track.recording
    if target is None and current is not None and current.mbid is None:
        target = current  # gains the MBID, as a library recording matched by text does
    release: MBRelease | None = None
    if album and (target is None or not _on_release_group(session, target.id)):
        finder = AlbumFinder(musicbrainz, musicbrainz.get_release, library_releases(session))
        release = finder.release(mb_recording)
    accepted = Accepted()
    if release is not None:
        prematched = {release_track_id(release, mbid): target} if target is not None else {}
        try:
            with session.begin_nested():
                release_group = import_release(
                    session, release, prematched, musicbrainz=musicbrainz
                )
        except (ReleaseConflict, RecordingConflict) as e:
            raise AcceptConflict(f"album {release.title!r} not added: {e}") from e
        target = session.exec(select(Recording).where(Recording.mbid == mbid)).one()
        accepted = Accepted(release, release_group)
        credit = render_artist_credit(release.artist_credit)
        what = f"on {release.title} — {credit}" if credit else f"on {release.title}"
    elif target is None:
        full = musicbrainz.get_recording(mbid)
        target = import_recording(session, full, musicbrainz=musicbrainz)
        what = "only the MBID" if not album else "on no release to add"
    else:
        if target.mbid is None:
            target.mbid = mbid
            if target.length_ms is None:
                target.length_ms = mb_recording.length
        what = "only the MBID" if not album else "on no release to add"
    session.flush()
    if track.recording_id != target.id:
        change_episode_track(session, track, target.id)
    return accepted, what


def reject(track: RadioEpisodeTrack) -> None:
    """None of the entry's open candidates is it: each is rejected (never offered or
    taken for it again), the outcome is ``dismissed``."""
    rejected = open_candidates(track)
    for candidate in rejected:
        candidate.state = MatchCandidateState.rejected
    detail = f"{len(rejected)} candidate(s) dismissed by hand"
    if track.musicbrainz_lookup is not MusicBrainzLookup.dismissed:
        detail += f"; the lookup: {track.musicbrainz_lookup_detail}"
    track.musicbrainz_lookup = MusicBrainzLookup.dismissed
    track.musicbrainz_lookup_detail = detail


def search(
    session: Session, musicbrainz: MusicBrainz, track: RadioEpisodeTrack, query: str
) -> None:
    """A MusicBrainz recording search for ``query`` (plain text): its hits, best fit to
    the station's text first, become the entry's first open candidates (reason
    ``searched``, replacing an earlier search's; a rejected one is offered again).
    Raises the MusicBrainz client's errors."""
    hits = musicbrainz.search_recordings(escape_lucene(query), limit=SEARCH_LIMIT)
    played = _played_ms(track)
    finder = AlbumFinder(musicbrainz, musicbrainz.get_release, library_releases(session))
    scored = []
    for hit in hits:
        measured = measure(track.artist_text, track.title_text, hit, played)
        detail = (
            why(measured, hit, played)
            if measured.reason is not None
            else f"fits {measured.score:.0f}"
        )
        scored.append(
            (
                -measured.score,
                finder.candidate(
                    hit, MatchCandidateReason.searched, detail, f"search: {query}", measured.score
                ),
            )
        )
    scored.sort(key=lambda pair: pair[0])
    _replace(
        track,
        [candidate for _, candidate in scored],
        reopen=True,
        replaced=lambda candidate: candidate.reason is MatchCandidateReason.searched,
    )


def _open_candidate(track: RadioEpisodeTrack, candidate_id: uuid.UUID) -> MatchCandidate:
    for candidate in open_candidates(track):
        if candidate.id == candidate_id:
            return candidate
    raise NotOpen(f"match_candidate {candidate_id} is no open candidate of the entry")


def _played_ms(track: RadioEpisodeTrack) -> int | None:
    """About how long the entry played (its slice), unless its time is an estimate."""
    source = track.source
    if track.offset_is_estimate or source is None or source.end_ms is None:
        return None
    return source.end_ms - (source.start_ms or 0)


def _on_release_group(session: Session, recording_id: uuid.UUID) -> bool:
    on_album = select(Track.id).where(Track.recording_id == recording_id)
    return session.exec(on_album).first() is not None


def _candidate_label(candidate: MatchCandidate) -> str:
    label = f"{candidate.title} — {candidate.artist_credit}" if candidate.artist_credit else ""
    label = label or candidate.title
    return f"{label} ({candidate.recording_mbid})" if candidate.recording_mbid else label


__all__ = [
    "AcceptConflict",
    "Accepted",
    "NotOpen",
    "accept",
    "clear_candidates",
    "in_review",
    "open_candidates",
    "reject",
    "rejected_mbids",
    "review_count",
    "reviewed",
    "search",
    "store_candidates",
]
