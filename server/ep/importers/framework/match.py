"""Matching an incoming proposal against the library (see the package docstring)."""

import uuid
from collections.abc import Iterable

from pydantic import ValidationError
from sqlalchemy.orm import selectinload
from sqlmodel import col, select

from ep.importers.albums import edition_problem, library_edition_problem, same_song
from ep.importers.artist_lookup import find_mb_artist
from ep.importers.framework._common import (
    _add_mb_artist,
    _artist_names,
    credit_name,
    mb_artist_key,
    mb_release_artists,
    release_label,
    track_label,
)
from ep.importers.framework.context import JobContext
from ep.importers.framework.issues import _issue_candidate, decide, existing
from ep.importers.mb_releases import mb_release_label
from ep.importers.musicbrainz import (
    ArtistNames,
    artist_names,
    artist_type,
    match_artist_names,
    propose_recordings,
)
from ep.importers.proposal import (
    NEW,
    SKIP,
    UNDECIDED,
    Choice,
    ExistingTarget,
    IncomingArtist,
    IncomingRelease,
    IncomingTrack,
    Issue,
    IssueKind,
    LogLevel,
    MusicBrainzTarget,
    Proposal,
    SkipTarget,
    Subject,
    SubjectType,
    Target,
    TargetKind,
    UndecidedTarget,
    issue_id,
)
from ep.matching import match_recording, match_release_group
from ep.matching.normalize import normalize_artist
from ep.metadata.musicbrainz import (
    MBArtist,
    MBRelease,
    MusicBrainzError,
    MusicBrainzNotFound,
    is_latin,
    render_artist_credit,
)
from ep.models import JobStage, Recording, ReleaseGroup, Track, rel


def match_proposal(ctx: JobContext, proposal: Proposal) -> None:
    """Map every undecided incoming item to the library (see the module docstring),
    except items waiting for the answer to an issue raised while building. Artists come
    last, and only those an imported item credits."""
    tracks = proposal.all_tracks()
    ctx.stage(JobStage.match, len(tracks) + len(proposal.artists))
    _follow_merged_mbids(ctx, proposal)
    taken: set[uuid.UUID] = set()
    for release in proposal.releases:
        if ctx.waiting(release.key):
            pass
        elif release.target.kind is TargetKind.skip:
            for track in release.tracks:
                track.target = SKIP
        elif release.release_mbid is not None:
            _match_mb_release(ctx, proposal, release, taken)
        else:
            if release.target.kind is TargetKind.undecided:
                _match_release_group(ctx, proposal, release)
            _match_tracks(ctx, proposal, release, taken)
        ctx.advance(len(release.tracks))
    for track in proposal.loose_tracks:
        if track.target.kind is TargetKind.undecided and not ctx.waiting(track.key):
            # A radio tracklist may play a recording twice: optional tracks neither
            # take library rows from each other nor from the job's other items.
            track.target = _match_track(ctx, proposal, track, None if track.optional else taken)
        ctx.advance()
    _match_artists(ctx, proposal)


def _follow_merged_mbids(ctx: JobContext, proposal: Proposal) -> None:
    """A track's recording MBID that MusicBrainz merged into another recording is the
    other's (a lookup of the old MBID gives the current recording): matching and the new
    recording use the current one. Only for undecided tracks whose MBID no library
    recording has (one that has it is the track's: matched by it), not on a release
    resolved to MusicBrainz (whose lookup gives current MBIDs), and not radio entries
    (``ep.importers.radio_albums`` follows theirs, with their library recordings). An
    MBID MusicBrainz does not know, or cannot be asked about, stays as it is."""
    resolved = {
        track.key
        for release in proposal.releases
        if release.release_mbid is not None
        for track in release.tracks
    }
    for track in proposal.all_tracks():
        mbid = track.mbid
        if (
            mbid is None
            or track.optional
            or track.key in resolved
            or track.target.kind is not TargetKind.undecided
            or ctx.session.exec(select(Recording.id).where(Recording.mbid == mbid)).first()
        ):
            continue
        try:
            current = ctx.musicbrainz.get_recording(mbid).id
        except MusicBrainzError, ValidationError:
            continue
        if current != mbid:
            ctx.log(f"{track_label(track)}: MusicBrainz recording {mbid} is merged into {current}")
            track.mbid = current


def _used_artist_keys(ctx: JobContext, proposal: Proposal) -> dict[str, bool]:
    """The incoming artists something imported credits, each with whether that is only
    ``optional`` tracks (an issue about the artist then does not block the job).
    Tracks that map to a library recording keep its credit: their artists are not
    needed."""
    used: dict[str, bool] = {}

    def use(keys: Iterable[str], optional: bool = False) -> None:
        for key in keys:
            used[key] = used.get(key, True) and optional

    for release in proposal.releases:
        if release.target.kind is TargetKind.skip:
            continue
        # A MusicBrainz release into a library release group, every track a library
        # recording: the rows keep their credits, nothing new credits its artists.
        if (
            release.release_mbid is not None
            and isinstance(release.target, ExistingTarget)
            and all(isinstance(track.target, ExistingTarget) for track in release.tracks)
        ):
            continue
        use(part.artist_key for part in release.credit)
        if release.release_mbid is not None and release.release_mbid in ctx.mb_releases:
            mb_release = ctx.mb_releases[release.release_mbid]
            use(mb_artist_key(artist.id) for artist in mb_release_artists(mb_release))
    for track in proposal.all_tracks():
        if track.target.kind is TargetKind.skip or isinstance(track.target, ExistingTarget):
            continue
        if track.optional and track.target.kind is TargetKind.undecided:
            continue  # waits for an answer; its artists are matched once it has one
        use((part.artist_key for part in track.credit), track.optional)
    return used


def _match_artists(ctx: JobContext, proposal: Proposal) -> None:
    used = _used_artist_keys(ctx, proposal)
    ctx.job.progress_total = ctx.job.progress_done + len(proposal.artists)
    failed: list[str] = []  # artists whose MusicBrainz lookup failed
    for artist in proposal.artists:
        if artist.key not in used:
            artist.target = SKIP
        elif artist.target.kind is TargetKind.undecided:
            if artist.mbid is None:
                _identify_artist(ctx, proposal, artist, failed)
            elif artist.key == mb_artist_key(artist.mbid):
                _name_mb_artist(ctx, artist)
            label = artist.name + (f" ({artist.disambiguation})" if artist.disambiguation else "")
            names = ArtistNames(artist.name, artist.sort_name or artist.name, artist.original_name)
            artist.target = decide(
                ctx,
                match_artist_names(ctx.session, names, artist.mbid),
                kind=IssueKind.uncertain_artist,
                subject=Subject(type=SubjectType.artist, key=artist.key, label=label),
                new=_mb_or_new(artist.mbid, label),
                can_skip=False,
                blocking=not used[artist.key],
            )
        ctx.advance()
    if failed:
        ctx.log(
            f"MusicBrainz artist lookup failed for {len(failed)} artist(s), matched by name: "
            f"{', '.join(repr(name) for name in failed)}; a retry of the job looks them up",
            LogLevel.warning,
        )


def _name_mb_artist(ctx: JobContext, artist: IncomingArtist) -> None:
    """A MusicBrainz artist (``mb_credit``) not named in Latin script takes its
    Latin-script alias as its name, and keeps its MusicBrainz name as the original name
    (``artist_names``; one request, only for such artists)."""
    if artist.original_name is not None or is_latin(artist.name):
        return
    assert artist.mbid is not None
    try:
        aliases = ctx.musicbrainz.get_artist(artist.mbid).aliases
    except (MusicBrainzError, ValidationError) as e:
        ctx.log(f"aliases of artist {artist.name!r} not read, name kept: {e}", LogLevel.warning)
        ctx.unavailable(f"the aliases of artist {artist.name!r}", e)
        return
    mb_artist = MBArtist(
        id=artist.mbid, name=artist.name, sort_name=artist.sort_name or "", aliases=aliases
    )
    names = artist_names(mb_artist, None)
    if names.original_name is None:
        ctx.log(f"artist {artist.name!r} has no Latin-script alias")
        return
    ctx.log(f"artist {names.original_name!r} is named {names.name!r}")
    artist.name, artist.sort_name, artist.original_name = (
        names.name,
        names.sort_name,
        names.original_name,
    )


def _identify_artist(
    ctx: JobContext, proposal: Proposal, artist: IncomingArtist, failed: list[str]
) -> None:
    """Give an incoming artist without MBID the MBID of its MusicBrainz artist, if
    ``find_mb_artist`` is sure, with the titles it is credited on as context; it also
    takes MusicBrainz's sort name, disambiguation and type where it has none, and
    keeps its name. A failed lookup is logged (the first) and added to ``failed``; the
    artist is matched by name, and the other artists are still looked up."""
    key = normalize_artist(artist.name)
    if not key:
        return
    if key not in ctx.mb_artists:

        def credits(item: IncomingRelease | IncomingTrack) -> bool:
            return any(part.artist_key == artist.key for part in item.credit)

        try:
            ctx.mb_artists[key] = find_mb_artist(
                ctx.musicbrainz,
                artist.name,
                release_titles=[r.title for r in proposal.releases if credits(r)],
                recording_titles=[t.title for t in proposal.all_tracks() if credits(t)],
            )
        except (MusicBrainzError, ValidationError) as e:
            if not failed:
                ctx.log(
                    f"MusicBrainz artist lookup failed, matching {artist.name!r} by name: {e}",
                    LogLevel.warning,
                )
            failed.append(artist.name)
            ctx.mb_artists[key] = None
            ctx.unavailable(f"the MusicBrainz artist of {artist.name!r}", e)
            return
    found = ctx.mb_artists[key]
    if found is None:
        return
    artist.mbid = found.id
    artist.sort_name = artist.sort_name or found.sort_name
    artist.disambiguation = artist.disambiguation or found.disambiguation
    artist.type = artist.type or artist_type(found)
    ctx.log(f"artist {artist.name!r} is MusicBrainz artist {found.name!r} ({found.id})")


def _mb_or_new(mbid: uuid.UUID | None, label: str | None = None) -> Target:
    return MusicBrainzTarget(mbid=mbid, label=label) if mbid else NEW


def _match_mb_release(
    ctx: JobContext, proposal: Proposal, release: IncomingRelease, taken: set[uuid.UUID]
) -> None:
    """A release resolved to MusicBrainz (``release_mbid``): its artists join the
    proposal; the release group is the library's by MBID (an issue if that one is from
    another release), else a library release group without MBID that matches (it gains
    the MBIDs), else new; tracks at positions the library release group has take their
    recordings, the others are matched with ``propose_recordings``."""
    session = ctx.session
    assert release.release_mbid is not None
    mb_release = ctx.mb_release(release.release_mbid)
    for artist in mb_release_artists(mb_release):
        _add_mb_artist(proposal, artist)
    subject = Subject(type=SubjectType.release, key=release.key, label=release_label(release))
    by_mbid = (
        session.exec(select(ReleaseGroup).where(ReleaseGroup.mbid == release.mbid)).first()
        if release.mbid
        else None
    )
    if (
        by_mbid is not None
        and by_mbid.release_mbid not in (None, release.release_mbid)
        and not _follows_edition(ctx, release, by_mbid, mb_release)
    ):
        _release_conflict(ctx, proposal, release, by_mbid, subject, taken)
        return
    if by_mbid is not None:
        release.target = existing(by_mbid)
    elif release.target.kind is TargetKind.undecided or isinstance(
        release.target, MusicBrainzTarget
    ):
        mb_label = f"{mb_release.title} — {render_artist_credit(mb_release.artist_credit)}"
        result = match_release_group(
            session,
            release.title,
            artist=credit_name(release.credit),
            artist_names=_artist_names(proposal, release.credit),
            mbid=release.mbid,
            release_mbid=release.release_mbid,
            barcode=release.barcode,
            date=release.date,
            release_date=mb_release.date,
        )
        release.target = decide(
            ctx,
            result,
            kind=IssueKind.uncertain_release_group,
            subject=subject,
            new=_mb_or_new(release.mbid, mb_label),
            can_skip=True,
        )
    match release.target:
        case ExistingTarget(id=release_group_id):
            _match_tracks_by_position(ctx, release, release_group_id, taken)
        case SkipTarget():
            for track in release.tracks:
                track.target = SKIP
            return
        case UndecidedTarget():
            return
    results = propose_recordings(session, mb_release)
    for track in release.tracks:
        result = results.get(track.mb_track_id) if track.mb_track_id else None
        if track.target.kind is not TargetKind.undecided or result is None:
            continue
        subject = Subject(type=SubjectType.track, key=track.key, label=track_label(track))
        track.target = decide(
            ctx,
            result,
            kind=IssueKind.uncertain_recording,
            subject=subject,
            new=_mb_or_new(track.mbid),
            can_skip=True,
            taken=taken,
        )


def _release_conflict(
    ctx: JobContext,
    proposal: Proposal,
    release: IncomingRelease,
    release_group: ReleaseGroup,
    subject: Subject,
    taken: set[uuid.UUID],
) -> None:
    issue = Issue(
        id=issue_id(IssueKind.release_conflict, release.key),
        kind=IssueKind.release_conflict,
        message=(
            f"{release_label(release)!r} is already in the library from another "
            f"MusicBrainz release ({release_group.release_mbid}); this is release "
            f"{release.release_mbid}. Add these files to the release group in the "
            "library, or skip them."
        ),
        subject=subject,
        candidates=[_issue_candidate(release_group, 100.0)],
        choices=[Choice.pick_candidate, Choice.skip],
    )
    answer = ctx.raise_issue(issue)
    if answer is None:
        release.target = UNDECIDED
    elif answer.choice is Choice.skip:
        release.target = SKIP
        for track in release.tracks:
            track.target = SKIP
    else:
        release.target = existing(release_group)
        _pair_same_songs(ctx, release, release_group, taken)
        release.release_mbid = None  # the tracks attach to the library's tracks
        _match_tracks(ctx, proposal, release, taken)


def _follows_edition(
    ctx: JobContext, release: IncomingRelease, release_group: ReleaseGroup, theirs: MBRelease
) -> bool:
    """Whether the library's release group, from another release of it, is to follow
    this one (``theirs``) instead: ``theirs`` has all its release's recordings at their
    positions (``ep.importers.albums.edition_problem``), and the library album has
    exactly its release's tracks and no files (``library_edition_problem``: an album
    radio added, say). Then the release goes into it (its tracks take the library's
    recordings at their positions), and when applying it follows ``theirs``
    (``follow_edition``: ``import_release`` adds the tracks it lacks)."""
    assert release_group.release_mbid is not None
    try:
        ours = ctx.mb_release(release_group.release_mbid)
    except MusicBrainzNotFound:
        return False
    if edition_problem(ours, theirs) or library_edition_problem(ctx.session, release_group, ours):
        return False
    ctx.log(
        f"{release_label(release)!r}: the library album {release_group.title!r} is from "
        f"{mb_release_label(ours)}, which this edition has all the tracks of; it is to follow "
        f"{mb_release_label(theirs)}"
    )
    release.target = existing(release_group)
    return True


def _pair_same_songs(
    ctx: JobContext,
    release: IncomingRelease,
    release_group: ReleaseGroup,
    taken: set[uuid.UUID],
) -> None:
    """Tracks of a MusicBrainz release going into the library's album from another
    release of it (the answer to ``release_conflict``) take the library recording of
    the album's track that is the same song: the same recording, else the one track
    ``ep.importers.albums.same_song`` is sure of (a recording of the same work, else the
    same title by an artist of it and of the same length). The others are matched as
    before (by position, then like loose tracks)."""
    if release.release_mbid is None or release_group.release_mbid is None:
        return
    theirs = ctx.mb_release(release.release_mbid)
    try:
        ours = ctx.mb_release(release_group.release_mbid)
    except MusicBrainzNotFound:
        return
    mb_tracks = {track.id: track for medium in theirs.media for track in medium.tracks}
    on_ours = {track.recording.id for medium in ours.media for track in medium.tracks}
    for track in release.tracks:
        mb_track = mb_tracks.get(track.mb_track_id) if track.mb_track_id else None
        if track.target.kind is not TargetKind.undecided or mb_track is None:
            continue
        how = "the same recording"
        mbid = mb_track.recording.id
        if mbid not in on_ours:
            sure = [match for match in same_song(mb_track.recording, ours) if match.sure]
            if len(sure) != 1:
                continue
            [match] = sure
            how = f"the same song as its track {match.number} {match.track.title!r} ({match.how})"
            mbid = match.track.recording.id
        recording = ctx.session.exec(select(Recording).where(Recording.mbid == mbid)).first()
        if (
            recording is None
            or recording.id in taken
            or all(t.release_group_id != release_group.id for t in recording.tracks)
        ):
            continue
        track.target = existing(recording)
        taken.add(recording.id)
        ctx.log(f"{track_label(track)}: on {release_group.title!r}, {how}")


def _match_tracks_by_position(
    ctx: JobContext, release: IncomingRelease, release_group_id: uuid.UUID, taken: set[uuid.UUID]
) -> None:
    """Tracks of a MusicBrainz release going into a library release group take the
    recording at their position there, unless it is another MusicBrainz recording (or
    the track's recording is in the library as another row)."""
    session = ctx.session
    release_group = session.exec(
        select(ReleaseGroup)
        .where(ReleaseGroup.id == release_group_id)
        .options(selectinload(rel(ReleaseGroup.tracks)).selectinload(rel(Track.recording)))
    ).one()
    at_position = {(t.disc, t.position): t.recording for t in release_group.tracks}
    mbids = [t.mbid for t in release.tracks if t.mbid]
    by_mbid = set(session.exec(select(Recording.mbid).where(col(Recording.mbid).in_(mbids))).all())
    for track in release.tracks:
        recording = at_position.get((track.disc, track.position))
        if track.target.kind is not TargetKind.undecided or recording is None:
            continue
        if recording.mbid == track.mbid or (recording.mbid is None and track.mbid not in by_mbid):
            track.target = existing(recording)
            taken.add(recording.id)


def _match_release_group(ctx: JobContext, proposal: Proposal, release: IncomingRelease) -> None:
    subject = Subject(type=SubjectType.release, key=release.key, label=release_label(release))
    result = match_release_group(
        ctx.session,
        release.title,
        artist=credit_name(release.credit),
        artist_names=_artist_names(proposal, release.credit),
        mbid=release.mbid,
        barcode=release.barcode,
        date=release.date,
    )
    release.target = decide(
        ctx,
        result,
        kind=IssueKind.uncertain_release_group,
        subject=subject,
        new=NEW,
        can_skip=True,
    )
    if release.target.kind is TargetKind.skip:
        for track in release.tracks:
            track.target = SKIP


def _match_tracks(
    ctx: JobContext, proposal: Proposal, release: IncomingRelease, taken: set[uuid.UUID]
) -> None:
    """Tracks of a release going into an existing release group take the recording of
    the track at their position there; others are matched like loose tracks."""
    at_position: dict[tuple[int, int], Track] = {}
    if isinstance(release.target, ExistingTarget):
        release_group = ctx.session.exec(
            select(ReleaseGroup)
            .where(ReleaseGroup.id == release.target.id)
            .options(selectinload(rel(ReleaseGroup.tracks)).selectinload(rel(Track.recording)))
        ).one()
        at_position = {(t.disc, t.position): t for t in release_group.tracks}
    for track in release.tracks:
        if track.target.kind is not TargetKind.undecided:
            continue
        if (existing_track := at_position.get((track.disc, track.position))) is not None:
            track.target = existing(existing_track.recording)
            taken.add(existing_track.recording_id)
        elif release.target.kind is not TargetKind.undecided:
            track.target = _match_track(ctx, proposal, track, taken)


def _match_track(
    ctx: JobContext, proposal: Proposal, track: IncomingTrack, taken: set[uuid.UUID] | None
) -> Target:
    subject = Subject(type=SubjectType.track, key=track.key, label=track_label(track))
    result = match_recording(
        ctx.session,
        track.title,
        artist=credit_name(track.credit),
        artist_names=_artist_names(proposal, track.credit),
        length_ms=track.length_ms,
        min_length_ms=track.min_length_ms,
        mbid=track.mbid,
        external_ids=[
            *(("isrc", isrc) for isrc in track.isrcs),
            *((e.scheme, e.value) for e in track.external_ids),
        ],
    )
    return decide(
        ctx,
        result,
        kind=IssueKind.uncertain_recording,
        subject=subject,
        new=NEW,  # with the track's MBID, if it has one
        can_skip=True,
        taken=taken,
        blocking=not track.optional,
    )
