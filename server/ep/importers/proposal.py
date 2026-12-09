"""The proposal of an import job: what applying it will do, and what needs deciding.

Every importer (folder, Bandcamp, YouTube, NTS) describes what it found as the same
structure, stored as JSON on ``import_job.proposal`` and shown by the review UI:

- ``media``: the audio files (or downloads still to be done) the sources will point at;
- ``artists``: the incoming artists, each mapped to a library artist, MusicBrainz or new;
- ``releases``: incoming release groups with their tracks; a track plays a whole medium
  or a time range of one (single-file albums, chapters, radio episodes: ``slice``
  sources);
- ``loose_tracks``: incoming recordings without a release group (a single video, a radio
  tracklist entry);
- ``radio``: a radio episode with its show and tracklist (NTS), whose entries are loose
  tracks;
- ``issues``: everything that needs the user, each with the choices available.

An open issue holds up the whole job (it stops at ``needs_review``) unless it is not
``blocking``: issues about ``optional`` tracks (radio tracklist entries) let the job
apply without those tracks; it then stays in ``needs_review`` until they are answered,
and running it again with the answers adds them.

Each incoming item has a stable ``key`` (built from what was imported, e.g. the file's
URI), so that an issue keeps its id when the job runs again, and an answer given in
review still applies.

Where an item goes (``Target``) and where a cover comes from (``IncomingCover``) are
unions discriminated by ``kind`` (``oneOf`` with a ``discriminator`` in OpenAPI): each
variant carries exactly the fields it needs. Importer-specific parts that are not
catalogue rows (the radio episode and its tracklist, ``radio``) are further fields of
``Proposal``, referring to the items here by key, and written by the importer's
``Importer.apply``.
"""

import uuid
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ep.models import (
    ArtistType,
    MatchCandidateReason,
    MusicBrainzLookup,
    RadioStation,
    ReleaseGroupType,
    SourceKind,
)
from ep.models.base import Timestamp


class Model(BaseModel):
    # Fields with defaults are still always present: required in the OpenAPI schema.
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


# Where an incoming item goes: a union discriminated by ``kind``


class TargetKind(StrEnum):
    existing = "existing"
    musicbrainz = "musicbrainz"
    new = "new"
    skip = "skip"
    undecided = "undecided"


class ExistingTarget(Model):
    """An entity already in the library."""

    kind: Literal[TargetKind.existing] = TargetKind.existing
    id: uuid.UUID
    # Display text, e.g. "Pastel Blues — Nina Simone".
    label: str


class MusicBrainzTarget(Model):
    """From MusicBrainz: the library row with this MBID if there is one by then, else a
    new row with MusicBrainz's metadata."""

    kind: Literal[TargetKind.musicbrainz] = TargetKind.musicbrainz
    mbid: uuid.UUID
    label: str | None = None


class NewTarget(Model):
    """A new entity, as entered (tags, page metadata)."""

    kind: Literal[TargetKind.new] = TargetKind.new


class SkipTarget(Model):
    """Not imported: the user chose to skip it, or nothing imported refers to it."""

    kind: Literal[TargetKind.skip] = TargetKind.skip


class UndecidedTarget(Model):
    """Waiting for the answer to an open issue (or not matched yet)."""

    kind: Literal[TargetKind.undecided] = TargetKind.undecided


type Target = Annotated[
    ExistingTarget | MusicBrainzTarget | NewTarget | SkipTarget | UndecidedTarget,
    Field(discriminator="kind"),
]

UNDECIDED = UndecidedTarget()
SKIP = SkipTarget()
NEW = NewTarget()


# Incoming items


class IncomingArtist(Model):
    key: str
    name: str
    sort_name: str | None = None
    # The name in its own script when ``name`` is a Latin-script alias of a MusicBrainz
    # artist ("跡部進一" for "Shinichi Atobe").
    original_name: str | None = None
    disambiguation: str = ""
    type: ArtistType | None = None
    mbid: uuid.UUID | None = None
    target: Target = UNDECIDED


class IncomingCreditPart(Model):
    artist_key: str
    credited_name: str
    join_phrase: str = ""


class Origin(Model):
    """A remote source a medium comes from (a YouTube link, a Bandcamp page): becomes the
    parent source of the file."""

    kind: SourceKind
    uri: str


class IncomingMedium(Model):
    """An audio file: in place (``path``), or to be downloaded by EP (``download``).

    A download is done by the framework after review (``Importer.download``), into a
    work directory of the job; on apply the file is moved to its place in the managed
    library and ``path`` is updated to it.
    """

    key: str
    # The file's ``ep://`` URI (``ep.repositories``; a download is in the managed
    # repository's work directory until applied); null while a download is pending.
    path: str | None
    # True if EP downloaded it into the managed library (``source.managed``).
    managed: bool = False
    # Where it comes from: becomes the parent source of the file. Required for downloads.
    origin: Origin | None = None
    # A download still to be done.
    download: bool = False
    media_type: str | None = None
    codec: str | None = None
    duration_ms: int | None = None
    size: int | None = None
    sha256: str | None = None
    sample_rate: int | None = None
    bit_depth: int | None = None
    bit_rate: int | None = None
    channels: int | None = None

    @model_validator(mode="after")
    def _download_has_origin(self) -> Self:
        if self.download and self.origin is None:
            raise ValueError("a medium to download needs an origin")
        return self


# Covers: a union discriminated by ``kind``


class CoverKind(StrEnum):
    embedded = "embedded"
    file = "file"
    url = "url"


class EmbeddedCover(Model):
    """The picture embedded in a medium's tags."""

    kind: Literal[CoverKind.embedded] = CoverKind.embedded
    medium_key: str


class FileCover(Model):
    """An image file, e.g. cover.jpg next to the audio files."""

    kind: Literal[CoverKind.file] = CoverKind.file
    # Its ``ep://`` URI.
    path: str


class UrlCover(Model):
    """An image on the web (Bandcamp artwork, a video thumbnail, a Cover Art Archive
    cover); ``fallback`` is the cover if it cannot be fetched (e.g. the picture embedded
    in a downloaded video's file)."""

    kind: Literal[CoverKind.url] = CoverKind.url
    url: str
    fallback: EmbeddedCover | None = None


type IncomingCover = Annotated[EmbeddedCover | FileCover | UrlCover, Field(discriminator="kind")]


class IncomingExternalId(Model):
    # e.g. deezer, nts, acr (ISRCs are in ``isrcs``).
    scheme: str
    value: str


class IncomingTrack(Model):
    key: str
    # The medium that plays it; null for a recording without audio (e.g. a radio
    # tracklist entry not found in the episode).
    medium_key: str | None
    # A time range within the medium (a ``slice`` source); null: the whole medium.
    start_ms: int | None = None
    end_ms: int | None = None
    disc: int = 1
    # Position on the disc; for a loose track, its place in the input (e.g. the
    # tracklist position of a radio episode entry).
    position: int
    title: str
    credit: list[IncomingCreditPart]
    length_ms: int | None = None
    isrcs: list[str] = Field(default_factory=list)
    # Further identifiers: matched like ISRCs, added to the recording on apply.
    external_ids: list[IncomingExternalId] = Field(default_factory=list)
    # MusicBrainz recording and release track.
    mbid: uuid.UUID | None = None
    mb_track_id: uuid.UUID | None = None
    # How long a radio play was detected playing (NTS: about up to the next detected
    # entry, talk and crossfades included; a play may be cut short): not the
    # recording's length (unlike ``length_ms``). Library matching drops fuzzy
    # candidates shorter than this (``match_recording``); the MusicBrainz lookup of
    # radio entries only drops recordings much longer (``ep.importers.radio_albums``).
    min_length_ms: int | None = None
    # An open issue about this track (or its artists) does not hold up the job: it
    # applies without the track and stays in the inbox until the issue is answered
    # (radio tracklist entries).
    optional: bool = False
    # The recording this track maps to.
    target: Target = UNDECIDED


class IncomingRelease(Model):
    key: str
    title: str
    credit: list[IncomingCreditPart]
    type: ReleaseGroupType = ReleaseGroupType.album
    date: str | None = None
    barcode: str | None = None
    # MusicBrainz release group and the release the tracks come from.
    mbid: uuid.UUID | None = None
    release_mbid: uuid.UUID | None = None
    cover: IncomingCover | None = None
    # As given by the source (Bandcamp): the label is shown in review, not imported;
    # the tags become tags of the release group if the import creates it
    # (``ep.notes.tags``).
    label: str | None = None
    tags: list[str] = Field(default_factory=list)
    tracks: list[IncomingTrack]
    # The release group this maps to.
    target: Target = UNDECIDED


# Issues


class IssueKind(StrEnum):
    # Several library artists could be this incoming artist.
    uncertain_artist = "uncertain_artist"
    # Several library release groups could be this incoming release.
    uncertain_release_group = "uncertain_release_group"
    # Several library recordings could be this incoming track.
    uncertain_recording = "uncertain_recording"
    # Several MusicBrainz releases could be this incoming release.
    uncertain_metadata = "uncertain_metadata"
    # The release group is in the library from another MusicBrainz release.
    release_conflict = "release_conflict"
    # The metadata the item refers to does not exist (a tagged MBID unknown to
    # MusicBrainz, a page that is gone).
    metadata_not_found = "metadata_not_found"
    # The input could not be fetched (network or server error, a bot check); retry.
    fetch_failed = "fetch_failed"
    # A service answered in a shape EP does not understand (an undocumented API
    # changed); retry once EP is updated.
    unexpected_response = "unexpected_response"
    # A file could not be read as audio.
    unreadable_file = "unreadable_file"
    # A download failed.
    download_failed = "download_failed"


class Choice(StrEnum):
    # Use one of the issue's candidates (``Answer.candidate_id``).
    pick_candidate = "pick_candidate"
    # Create a new entity instead of using a candidate.
    create_new = "create_new"
    # Import the item as entered (tags, page metadata), without MusicBrainz.
    keep_as_entered = "keep_as_entered"
    # Do not import this item; the rest of the job goes ahead.
    skip = "skip"
    # Try again (read the file, download, look up); not stored as a decision.
    retry = "retry"


class SubjectType(StrEnum):
    artist = "artist"
    release = "release"
    track = "track"
    medium = "medium"
    radio_episode = "radio_episode"


class Subject(Model):
    """The incoming item an issue is about (``key`` in ``artists``, ``releases``, the
    releases' ``tracks``, ``loose_tracks`` or ``media``; for ``radio_episode``, the
    episode URL)."""

    type: SubjectType
    key: str
    label: str


class CandidateType(StrEnum):
    artist = "artist"
    release_group = "release_group"
    recording = "recording"
    musicbrainz_release = "musicbrainz_release"
    musicbrainz_recording = "musicbrainz_recording"


class IssueCandidate(Model):
    type: CandidateType
    # Library ID, or the MBID for MusicBrainz candidates.
    id: uuid.UUID
    title: str
    # Artist credit, disambiguation.
    subtitle: str | None = None
    # Further facts: date, country, format, track count, length.
    detail: str | None = None
    # 0-100, higher is better.
    score: float


class Answer(Model):
    choice: Choice
    # For ``pick_candidate``: one of the issue's candidates.
    candidate_id: uuid.UUID | None = None


class Issue(Model):
    # Stable across runs of the job: "<kind>:<subject key>".
    id: str
    kind: IssueKind
    message: str
    subject: Subject
    # Best first; empty for kinds without candidates.
    candidates: list[IssueCandidate] = Field(default_factory=list)
    # Most likely first: clients pre-select the first. For an uncertain match,
    # ``pick_candidate`` (meaning the best candidate) comes first only if that is a
    # likely match, else ``create_new`` does (``ep.importers.framework.issue_choices``).
    choices: list[Choice]
    # The user's answer; null while the issue is open. Set when the answer is submitted
    # (``POST /imports/{id}/review``), before the job runs again.
    answer: Answer | None = None
    # While open, the job does not apply. Non-blocking issues (about ``optional`` tracks,
    # failed downloads, unreadable files) leave out what they concern: the job applies
    # without it and waits for the answer afterwards.
    blocking: bool = True


def issue_id(kind: IssueKind, subject_key: str) -> str:
    return f"{kind}:{subject_key}"


# Radio (``Proposal.radio``): written by the importer (``ep.importers.radio_episodes``)


class IncomingImage(Model):
    url: str
    # The image fetched into the job's work directory (its ``ep://`` URI); null if it
    # could not be fetched.
    path: str | None = None


class IncomingRadioShow(Model):
    station: RadioStation
    slug: str
    name: str
    description: str = ""
    image: IncomingImage | None = None


class IncomingRadioEpisode(Model):
    slug: str
    name: str
    description: str = ""
    broadcast_at: Timestamp | None = None
    location: str | None = None
    # The episode page.
    url: str
    image: IncomingImage | None = None
    # As given by the station: tags of the episode if the import creates it
    # (``ep.notes.tags``).
    genres: list[str] = Field(default_factory=list)
    moods: list[str] = Field(default_factory=list)


class IncomingRadioEpisodeTrack(Model):
    """A radio episode track (a tracklist row): the station's text, and the loose
    track (``track_key``) that maps it to a recording and, with a time range, to a
    slice of the episode file."""

    position: int
    track_key: str
    artist_text: str
    title_text: str
    # Within the episode; null if the station gives no time.
    start_ms: int | None = None
    end_ms: int | None = None
    offset_is_estimate: bool = False
    # The MusicBrainz album the entry's recording is on, found while building
    # (``ep.importers.radio_albums``); null if none was found or looked for.
    album: IncomingRadioAlbum | None = None
    # How the MusicBrainz lookup went (stored on the episode track); null before it ran.
    lookup: IncomingRadioLookup | None = None
    # A person's decision on the entry's candidates in the library (an earlier import):
    # an accepted entry is not looked up again, a dismissed one keeps that outcome
    # unless the lookup finds something new; null if none.
    reviewed: IncomingRadioLookup | None = None
    # MusicBrainz recordings a person said the entry is not: never taken or offered.
    rejected_mbids: list[uuid.UUID] = Field(default_factory=list)
    # The library recording an earlier import made of the entry (without an MBID) that
    # is the library recording the lookup found (the track's target): applying merges it
    # into that one (``ep.recordings``); null if none.
    merge_recording_id: uuid.UUID | None = None
    # The MBID the station gave (or the entry's library recording has) when MusicBrainz
    # has merged that recording into another: the track has the current MBID, and the
    # entry's library recording with this one gets it when applying, or is merged into
    # the library recording with it (``ep.importers.radio_albums``); null if none.
    merged_mbid: uuid.UUID | None = None
    # The MBID the station gave (or the entry's library recording has) when its
    # recording does not fit the station's text and the lookup found another that does:
    # the track has that one's MBID, and the entry's library recording with this one
    # gets it when applying, or is merged into the library recording with it, as for
    # ``merged_mbid`` (``ep.importers.radio_albums``); null if none.
    replaced_mbid: uuid.UUID | None = None


class IncomingRadioLookup(Model):
    """The outcome of a radio entry's MusicBrainz lookup (``ep.importers.radio_albums``)."""

    outcome: MusicBrainzLookup
    # What was found, or why nothing was (for people: not a stable format).
    detail: str = ""


class IncomingMatchCandidate(Model):
    """A recording a radio entry may be that its MusicBrainz lookup did not take without
    asking (``ep.importers.radio_albums``): stored as a ``match_candidate`` for review.
    A MusicBrainz recording (``recording_mbid``) or a library recording
    (``recording_id``, with ``track_id`` if it is that track of an album)."""

    recording_mbid: uuid.UUID | None = None
    recording_id: uuid.UUID | None = None
    track_id: uuid.UUID | None = None
    title: str
    artist_credit: str = ""
    length_ms: int | None = None
    # The release accepting it would add as an album (``release_addable``), else one
    # it is on; null if none is known.
    release_mbid: uuid.UUID | None = None
    release_title: str | None = None
    release_type: str | None = None
    release_date: str | None = None
    release_addable: bool = False
    reason: MatchCandidateReason
    # For people: why it was not taken, and how it was found.
    reason_detail: str = ""
    found_by: str = ""
    # How well title and artist fit the station's text (0-100).
    score: float | None = None


class IncomingRadioAlbum(Model):
    """A MusicBrainz release a radio entry plays a track of: applying adds it as a
    release group (radio-only until it has files, ``ep.radio``), with the entry's
    recording as that track."""

    release_mbid: uuid.UUID
    mb_track_id: uuid.UUID
    # "Title — Artist", for the review.
    label: str
    # The Cover Art Archive's front cover (the release group's if the release has none),
    # fetched while building.
    cover: IncomingImage | None = None
    # The release a library album is from that is to follow this one instead, another
    # edition with all its tracks (``ep.importers.radio_albums``); null if none.
    edition_of: uuid.UUID | None = None


class IncomingRadioCover(Model):
    """The Cover Art Archive cover for a library release group without one that a radio
    entry's recording is a track of (``ep.importers.radio_albums``), fetched while
    building; applying sets it if the release group still has none."""

    release_group_id: uuid.UUID
    # The release group's title, for the review.
    label: str
    cover: IncomingImage


class IncomingRadio(Model):
    show: IncomingRadioShow
    episode: IncomingRadioEpisode
    # The episode's audio (``Proposal.media``).
    medium_key: str
    entries: list[IncomingRadioEpisodeTrack] = Field(default_factory=list)
    # Covers for library release groups the entries' recordings are on.
    library_covers: list[IncomingRadioCover] = Field(default_factory=list)


class Proposal(Model):
    media: list[IncomingMedium] = Field(default_factory=list)
    artists: list[IncomingArtist] = Field(default_factory=list)
    releases: list[IncomingRelease] = Field(default_factory=list)
    loose_tracks: list[IncomingTrack] = Field(default_factory=list)
    radio: IncomingRadio | None = None
    issues: list[Issue] = Field(default_factory=list)

    def open_issues(self) -> list[Issue]:
        return [issue for issue in self.issues if issue.answer is None]

    def blocking_issues(self) -> list[Issue]:
        """Open issues that keep the job from applying."""
        return [issue for issue in self.open_issues() if issue.blocking]

    def medium(self, key: str) -> IncomingMedium:
        return next(medium for medium in self.media if medium.key == key)

    def artist(self, key: str) -> IncomingArtist:
        return next(artist for artist in self.artists if artist.key == key)

    def all_tracks(self) -> list[IncomingTrack]:
        return [track for release in self.releases for track in release.tracks] + list(
            self.loose_tracks
        )

    def used_media(self) -> set[str]:
        """Keys of the media something imported needs: a track not skipped, or the radio
        episode (its audio, even when no tracklist entry has a time on it)."""
        used = {
            track.medium_key
            for track in self.all_tracks()
            if track.medium_key is not None and track.target.kind is not TargetKind.skip
        }
        if self.radio is not None:
            used.add(self.radio.medium_key)
        return used


# Log


class LogLevel(StrEnum):
    info = "info"
    warning = "warning"
    error = "error"


class LogEntry(Model):
    at: Timestamp
    level: LogLevel
    message: str


def credit_name(parts: Sequence[IncomingCreditPart]) -> str:
    """A credit as one name: "A, B & C"."""
    return "".join(part.credited_name + part.join_phrase for part in parts)
