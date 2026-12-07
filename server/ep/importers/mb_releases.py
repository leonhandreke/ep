"""MusicBrainz releases of a recording: which kind each is, and which one to add for it.

``pick_release``, the release to add for a recording (radio albums,
``ep.importers.albums``): an official release of an Album, EP or Single release group
without secondary types other than Soundtrack (no compilations, live albums, DJ mixes,
remixes); only if there is none, an official compilation credited to one of the
recording's artists (not live, not a DJ mix: Popol Vuh's "Tantric Songs" for a track
only on compilations; never a Various Artists compilation, which would bring every
other artist's recordings and credits as rows of their own). Albums before EPs before
singles, then the oldest release group; of its releases the most popular
(``best_in_group``: ListenBrainz listeners and Discogs collections,
``ep.metadata.popularity``), else the oldest (undated last). A release group in the
library already from a MusicBrainz release keeps that release: only it is used, if the
recording is on it.

The kinds (``is_studio``, ``is_own_compilation``, ...) also rank recording search hits
(``ep.importers.recordings``); the labels name releases and recordings in logs and
lookup details.
"""

import uuid
from collections.abc import Collection, Iterable, Sequence

from sqlmodel import Session, col, select

from ep.metadata.musicbrainz import (
    MBArtistCreditPart,
    MBRecording,
    MBRelease,
    MBReleaseGroup,
    render_artist_credit,
)
from ep.metadata.popularity import NO_POPULARITY, Popularity
from ep.models import ReleaseGroup

# Release group types, preferred first.
PRIMARY_TYPES = ("Album", "EP", "Single")
# Secondary types a studio release can have.
_ALLOWED_SECONDARY_TYPES = {"Soundtrack"}
_COMPILATION = "Compilation"
# Secondary types of releases whose recordings are not what a radio station plays as
# the track: a recording only on such releases is not taken without an album.
NOT_THE_PLAY = {"Live", "DJ-mix"}


def pick_release(
    releases: Sequence[MBRelease],
    library_releases: dict[uuid.UUID, uuid.UUID | None],
    artists: Collection[uuid.UUID] = (),
    popularity: Popularity = NO_POPULARITY,
) -> MBRelease | None:
    """The release to add for a recording on these releases (see the module docstring).
    ``library_releases``: MusicBrainz release group ID -> the release the library's
    release group is from; ``artists``: the MBIDs of the recording's artists, whose
    own compilations are taken when the recording is on no studio release;
    ``popularity``: which release of the chosen group (``best_in_group``)."""

    def usable(release: MBRelease) -> bool:
        assert release.release_group is not None
        chosen = library_releases.get(release.release_group.id)
        return chosen is None or chosen == release.id

    for kind in (is_studio, lambda release: is_own_compilation(release, artists)):
        candidates = [release for release in releases if kind(release) and usable(release)]
        if candidates:
            group = min(candidates, key=release_order).release_group
            assert group is not None
            in_group = [r for r in candidates if r.release_group and r.release_group.id == group.id]
            return best_in_group(in_group, popularity)
    return None


def best_in_group(releases: Sequence[MBRelease], popularity: Popularity) -> MBRelease:
    """The release of a release group to take, of these: the most popular
    (``Popularity.release_scores``: ListenBrainz listeners and Discogs collections),
    else (ties, or no source knows any) the oldest (``release_order``)."""
    scores = popularity.release_scores(releases)
    return min(releases, key=lambda release: (-scores.get(release.id, 0.0), release_order(release)))


def release_order(release: MBRelease) -> tuple:
    """``pick_release``'s order: by type, the release group's date, the release's."""
    group = release.release_group
    assert group is not None and group.primary_type is not None
    group_date = group.first_release_date or release.date
    return (
        PRIMARY_TYPES.index(group.primary_type),
        group_date is None,
        group_date or "",
        str(group.id),
        release.date is None,
        release.date or "",
        str(release.id),
    )


def is_studio(release: MBRelease) -> bool:
    """An official studio release: an Album, EP or Single without secondary types other
    than Soundtrack."""
    group = release.release_group
    return release.status == "Official" and group is not None and is_studio_group(group)


def is_studio_group(group: MBReleaseGroup) -> bool:
    return (
        group.primary_type in PRIMARY_TYPES
        and set(group.secondary_types) <= _ALLOWED_SECONDARY_TYPES
    )


def is_compilation(release: MBRelease) -> bool:
    """An official compilation: an Album, EP or Single with the secondary type
    Compilation, and none other than Soundtrack (not live, not a DJ mix)."""
    group = release.release_group
    return release.status == "Official" and group is not None and is_compilation_group(group)


def is_compilation_group(group: MBReleaseGroup) -> bool:
    return (
        group.primary_type in PRIMARY_TYPES
        and _COMPILATION in group.secondary_types
        and set(group.secondary_types) <= _ALLOWED_SECONDARY_TYPES | {_COMPILATION}
    )


def is_own_compilation(release: MBRelease, artists: Collection[uuid.UUID]) -> bool:
    """A compilation credited to one of these artists (the recording's): not "Various
    Artists", whose compilations would bring as many other artists' recordings."""
    group = release.release_group
    credit = release.artist_credit or (group.artist_credit if group is not None else [])
    return is_compilation(release) and not artist_ids(credit).isdisjoint(artists)


def artist_ids(credit: Iterable[MBArtistCreditPart]) -> set[uuid.UUID]:
    return {part.artist.id for part in credit}


def minutes(ms: int | None) -> str:
    if ms is None:
        return "?"
    seconds = round(ms / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def group_type(group: MBReleaseGroup) -> str | None:
    """ "Album", "Album + Compilation", ..."""
    types = [t for t in (group.primary_type, *group.secondary_types) if t]
    return " + ".join(types) or None


def telling_release(releases: Sequence[MBRelease]) -> MBRelease | None:
    """The release that says most about a recording no release is added for: the
    oldest official one, else the oldest."""
    if not releases:
        return None
    official = [release for release in releases if release.status == "Official"] or releases
    return min(official, key=lambda release: (release.date is None, release.date or ""))


def credit_label(title: str, credit: list[MBArtistCreditPart]) -> str:
    return f"{title} — {render_artist_credit(credit)}" if credit else title


def mb_release_label(release: MBRelease) -> str:
    """ "Title (2006-12-22, JP, <MBID>)"."""
    about = ", ".join(str(part) for part in (release.date, release.country, release.id) if part)
    return f"{release.title} ({about})"


def mb_recording_label(recording: MBRecording) -> str:
    return f"{credit_label(recording.title, recording.artist_credit)} ({recording.id})"


def release_track_id(release: MBRelease, recording_mbid: uuid.UUID) -> uuid.UUID:
    return next(
        track.id
        for medium in release.media
        for track in medium.tracks
        if track.recording.id == recording_mbid
    )


def has_recording(release: MBRelease, recording_mbid: uuid.UUID) -> bool:
    return any(
        track.recording.id == recording_mbid for medium in release.media for track in medium.tracks
    )


def library_releases(
    session: Session, group_mbids: Collection[uuid.UUID] | None = None
) -> dict[uuid.UUID, uuid.UUID | None]:
    """The library's release groups with a MusicBrainz ID (one of ``group_mbids``, if
    given): the release each is from."""
    query = select(ReleaseGroup.mbid, ReleaseGroup.release_mbid).where(
        col(ReleaseGroup.mbid).is_not(None)
    )
    if group_mbids is not None:
        query = query.where(col(ReleaseGroup.mbid).in_(group_mbids))
    rows = session.exec(query).all()
    return {mbid: release_mbid for mbid, release_mbid in rows if mbid is not None}
