"""The MusicBrainz album of a recording, and how it relates to the library's albums.

``AlbumFinder.lookup`` finds the recording (``ep.importers.recordings``) and the
release to add for it (``ep.importers.mb_releases.pick_release``), quietly and only
when sure. A release group in the library already from a MusicBrainz release keeps that
release: only it is used, if the recording is on it. So does one an earlier lookup of
the job found an album of: one release per release group and job, not two pressings of
it beside each other.

When the album ``pick_release`` would take for a recording, were the library empty, is
another pressing of one the library (or the job) has, and the recording is not on that
one (``AlbumFinder._other_pressing``), the recording is the track of the library's (or
the job's) release that is the same song (``same_song``; the recording is looked up once
for its credit, length and works): a recording of the same work (remasters and reissues
share it; release lookups give the works of their recordings), else the same title by
one of its artists and of the same length (within ``SAME_SONG_LENGTH_MS``), or a medley
("A / B") whose first part is the title, of the same length. A single such track is
taken: on a library album, outcome ``same_song`` (the caller maps to its recording); on
the job's album it is the recording's track (outcome ``album``). Several, or only ones
that fit by title but not by length: nothing is taken, the detail names them ("its
track may be the same song, not surely").

When no track of the library's (or the job's) release is the same song, the recording
is only on another edition (``AlbumFinder._other_edition``). If that edition is
official, of the same release group, not live or a DJ mix, and has every recording of
the album's release at its position (``edition_problem``: no track changes), the album
follows it: the job's at once (``AlbumFinder.switched``), the library's when applying
(``Lookup.edition_of``, ``follow_edition``: its ``release_mbid`` becomes the edition's
and ``import_release`` adds the tracks it lacks), but only if the library album's tracks
are exactly its release's and none has a file or link (``library_edition_problem``;
checked again when applying). Otherwise nothing is taken (outcome ``no_album``, the
detail says why).

Which pressing a job adds of an album several lookups find: ``AlbumFinder.prefer``.
"""

import re
import uuid
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from typing import Protocol, Self

from sqlmodel import Session, select

from ep.importers.fingerprints import Fingerprints
from ep.importers.mb_releases import (
    NOT_THE_PLAY,
    artist_ids,
    best_in_group,
    credit_label,
    group_type,
    has_recording,
    is_compilation,
    library_releases,
    mb_recording_label,
    mb_release_label,
    minutes,
    pick_release,
    telling_release,
)
from ep.importers.proposal import IncomingMatchCandidate
from ep.importers.recordings import RecordingFinder, RecordingQuery, Tally
from ep.matching.match import AUTO_MATCH_SCORE, numbers, text_score
from ep.matching.normalize import normalize_title
from ep.metadata.musicbrainz import (
    MBRecording,
    MBRelease,
    MBTrack,
    MusicBrainz,
    render_artist_credit,
)
from ep.metadata.popularity import NO_POPULARITY, Popularity
from ep.models import MatchCandidateReason, MusicBrainzLookup, ReleaseGroup, Track
from ep.recordings import has_library_source

# Two pressings' recordings of a song this close in length are the same song, if their
# titles fit (``same_song``).
SAME_SONG_LENGTH_MS = 15_000
# A medley's titles: "Wo bist Du… / Gesegnet Du…".
_MEDLEY = re.compile(r"\s+/\s+")


class ReleaseLookups(Protocol):
    """What album placement needs of an import job (``JobContext`` is one): the
    database, MusicBrainz, and full releases fetched once per job. A protocol, not
    ``JobContext`` itself: the import framework uses this module, not the other way
    round."""

    session: Session
    musicbrainz: MusicBrainz
    popularity: Popularity

    def mb_release(self, mbid: uuid.UUID) -> MBRelease: ...


class EditionConflict(Exception):
    """A library album cannot follow another edition of its release (why: ``str()``)."""


def follow_edition(
    ctx: ReleaseLookups, edition_of: uuid.UUID, edition: MBRelease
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


class AlbumFinder:
    """MusicBrainz lookups of recordings and their albums, remembered for the job.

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
        fingerprints: Fingerprints | None = None,
        library_edition: Callable[[MBRelease], str | None] = lambda _: None,
        popularity: Popularity = NO_POPULARITY,
    ) -> None:
        self.popularity = popularity
        self.recording_finder = RecordingFinder(musicbrainz, fingerprints, popularity)
        self.library_edition = library_edition
        self.mb_release = mb_release
        # The library's release groups and those chosen in this job so far.
        self.library_releases = dict(library_releases)
        # Release groups not in the library whose release this job chose: group -> release.
        self.chosen: dict[uuid.UUID, uuid.UUID] = {}
        # Releases this job chose and then left for another edition with all their
        # recordings (``_other_edition``): release -> the edition.
        self.switched: dict[uuid.UUID, uuid.UUID] = {}
        # The library's release groups as the job started (``restart``).
        self._library_releases = dict(library_releases)

    @classmethod
    def for_job(cls, ctx: ReleaseLookups, fingerprints: Fingerprints | None = None) -> Self:
        """The finder of an import job: the library's albums as they are, releases
        fetched through the job (``JobContext.mb_release``), and whether a library album
        can follow another edition (``library_edition_problem``)."""

        def library_edition(ours: MBRelease) -> str | None:
            query = select(ReleaseGroup).where(ReleaseGroup.release_mbid == ours.id)
            if (release_group := ctx.session.exec(query).first()) is None:
                return "the library has no album from it"
            return library_edition_problem(ctx.session, release_group, ours)

        return cls(
            ctx.musicbrainz,
            ctx.mb_release,
            library_releases(ctx.session),
            fingerprints,
            library_edition,
            ctx.popularity,
        )

    def album_of(self, mb_recording: MBRecording, how: str) -> Lookup | None:
        """The album of a recording known already (found ``how``), as ``lookup`` places
        the recordings it finds: the release to add, the library album's track that is
        the same song (from another pressing), or why there is none; None if the
        recording is on no release ``pick_release`` takes."""
        return self._place(mb_recording, how, Tally())

    def lookup(
        self,
        query: RecordingQuery,
        mbid: uuid.UUID | None = None,
        exclude: Collection[uuid.UUID] = (),
    ) -> Lookup:
        """The recording and its album, as far as they are found, and how the lookup
        went. ``mbid``: its recording's MBID, if known; ``exclude``: recordings a person
        said it is not (never taken, nor offered). A given MBID whose recording does not
        fit the text is only a hint (see the module docstring)."""
        tally = Tally(exclude=set(exclude))
        if mbid in tally.exclude:
            mbid = None
        if mbid is None or (misfit := self.recording_finder.given_misfit(query, mbid)) is None:
            return self._look_up(query, mbid, tally)
        found = self._look_up(query, None, tally)
        given = f"the given MBID's recording {misfit}, which does not fit the station's text"
        if found.recording is not None:
            return replace(found, detail=f"{found.detail}; not {given}", replaced_mbid=mbid)
        taken = self._look_up(query, mbid, Tally(exclude=tally.exclude))
        return replace(taken, detail=f"{taken.detail}; though {given} (then: {found.detail})")

    def _look_up(
        self,
        query: RecordingQuery,
        mbid: uuid.UUID | None,
        tally: Tally,
    ) -> Lookup:
        """``lookup``, with the given MBID taken as it is (None: found otherwise)."""
        identified: tuple[str, MBRecording] | None = None
        fitting: dict[uuid.UUID, tuple[str, MBRecording]] = {}
        # Tracks of another pressing's album that may be the entry's song, not surely.
        unsure: Lookup | None = None
        for how, recordings, sure in self.recording_finder.candidates(query, mbid, tally):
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
                f"{how}: {mb_recording_label(mb_recording)}, on no release to add{tally.note()}",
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
                f"not fit the station's text; then {tally.nothing()}",
            )
        if not tally.requests:
            return Lookup(
                MusicBrainzLookup.not_searchable, f"unknown artist or title{tally.note()}"
            )
        outcome = MusicBrainzLookup.rejected if tally.misfits else MusicBrainzLookup.no_hits
        return Lookup(outcome, tally.nothing() + tally.note())

    def _place(self, mb_recording: MBRecording, how: str, tally: Tally) -> Lookup | None:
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
            f"{how}: {mb_recording_label(mb_recording)}, on "
            f"{credit_label(release.title, release.artist_credit)}{tally.note()}",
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
        tally: Tally,
    ) -> Lookup | None:
        """The entry's recording is on ``theirs``, another pressing of the album the
        library or the job has from ``ours``: the track of ``ours`` that is the same song
        (``same_song``) if there is one for sure (then the entry is that track's
        recording); else nothing is taken (the detail names those that may be); if no
        track fits at all, the other edition (``_other_edition``)."""
        full = self.recording_finder.full(mb_recording.id)
        matches = [
            match
            for match in same_song(full, ours)
            if match.track.recording.id not in tally.exclude
        ]
        found = (
            f"{how}: {mb_recording_label(full)}, on {mb_release_label(theirs)}, another pressing "
            f"of {mb_release_label(ours)}"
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
        tally: Tally,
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
        if problem is None and has_recording(release, mb_recording.id):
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
        recordings found on the group are on; ties: the first pass's, then the most
        popular (``best_in_group``). Then ``restart`` with these as the job's choices.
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
                for release in self.recording_finder.releases_of(recording.id):
                    if release.release_group is None or release.release_group.id != group:
                        continue
                    if pick_release([release], {}, artist_ids(recording.artist_credit)) is None:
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
                preferred[group] = best_in_group(best, self.popularity).id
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
        releases = self.recording_finder.releases.get(hit.id) or hit.releases
        chosen = pick_release(
            releases, self.library_releases, artist_ids(hit.artist_credit), self.popularity
        )
        shown = chosen or telling_release(releases)
        if shown is not None:
            candidate.release_mbid, candidate.release_title = shown.id, shown.title
            candidate.release_date = shown.date
            if (group := shown.release_group) is not None:
                candidate.release_type = group_type(group)
                candidate.release_date = group.first_release_date or shown.date
            candidate.release_addable = chosen is not None
        return candidate

    def release(self, mb_recording: MBRecording) -> MBRelease | None:
        """The release of ``pick_release`` for the recording, fetched in full."""
        chosen = self._pick(mb_recording, self.library_releases)
        if chosen is None:
            return None
        release = self.mb_release(chosen.id)
        return release if has_recording(release, mb_recording.id) else None

    def _pick(
        self, mb_recording: MBRecording, library_releases: dict[uuid.UUID, uuid.UUID | None]
    ) -> MBRelease | None:
        """``pick_release`` among the recording's releases."""
        mbid = mb_recording.id
        releases = self.recording_finder.releases_of(mbid)
        artists = artist_ids(mb_recording.artist_credit)
        chosen = pick_release(releases, library_releases, artists, self.popularity)
        if chosen is None and not artists and any(map(is_compilation, releases)):
            # Given by MBID: whose compilations are its artists' own needs its credit.
            artists = artist_ids(self.recording_finder.full(mbid).artist_credit)
            chosen = pick_release(releases, library_releases, artists, self.popularity)
        return chosen

    def current_mbid(self, mbid: uuid.UUID) -> uuid.UUID:
        """``RecordingFinder.current_mbid``."""
        return self.recording_finder.current_mbid(mbid)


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
    # recording does not fit the station's text (``RecordingFinder.given_misfit``).
    replaced_mbid: uuid.UUID | None = None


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
    if NOT_THE_PLAY & set(group.secondary_types):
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
    artists = artist_ids(recording.artist_credit)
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
            if artists and credit and artists.isdisjoint(artist_ids(credit)):
                continue
            length = track.length or theirs.length
            same_length = (
                recording.length is not None
                and length is not None
                and abs(recording.length - length) <= SAME_SONG_LENGTH_MS
            )
            lengths = f"{minutes(recording.length)} and {minutes(length)} long"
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
