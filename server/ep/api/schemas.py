"""Request and response schemas.

Create schemas list required fields without defaults. Update (PATCH) schemas default
every field to ``MISSING``: omitted fields are left alone, an explicit ``null`` clears a
nullable field (as in JSON Merge Patch), and non-nullable fields do not accept ``null``.

Timestamps in responses are ``Timestamp``: RFC 3339 in UTC with three fractional digits.
"""

import uuid
from datetime import date
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    MISSING,
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    computed_field,
    model_validator,
)

from ep import API_PREFIX, covers
from ep.importers.proposal import Choice, IssueKind, LogEntry, Proposal
from ep.models import (
    ArtistType,
    EntityType,
    ImportKind,
    JobStage,
    JobState,
    MatchCandidateReason,
    MusicBrainzLookup,
    RadioStation,
    ReleaseGroupType,
    SourceKind,
)
from ep.models.base import Timestamp
from ep.notes.links import format_link
from ep.playback import PlayState
from ep.service_links import LinkService
from ep.urls import LinkKind

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _check_partial_date(value: str) -> str:
    year, month, day = (int(part) for part in (*value.split("-"), "1", "1")[:3])
    date(year, month, day)  # raises ValueError for an impossible month or day
    return value


PartialDate = Annotated[
    str,
    StringConstraints(pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$"),
    AfterValidator(_check_partial_date),
]
"""A date as ``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD``."""


class Page(BaseModel):
    """Limit/offset pagination for list endpoints."""

    limit: int = Field(100, ge=1, le=1000)
    offset: int = Field(0, ge=0)


class Read(BaseModel):
    # Fields with defaults (``playback``) are still always present in responses: mark
    # them required in the OpenAPI schema, for the generated client.
    model_config = ConfigDict(
        from_attributes=True, json_schema_serialization_defaults_required=True
    )

    id: uuid.UUID
    created_at: Timestamp
    updated_at: Timestamp

    @classmethod
    def from_row(cls, row: object, **fields: Any) -> Self:
        """This read of a row (its attributes, as ``model_validate`` reads them) with
        the ``fields`` the row does not have (a detail's counts, how it plays, ...)."""
        own = {
            name: getattr(row, name)
            for name in cls.model_fields
            if name not in fields and hasattr(row, name)
        }
        return cls.model_validate({**own, **fields}, from_attributes=True)


def _link(type: EntityType, id: uuid.UUID, mbid: uuid.UUID | None, title: str) -> str:
    return format_link(type, mbid or id, title)


# Artist credits


class NewArtistIn(BaseModel):
    """An artist created with the credit (e.g. while writing a note)."""

    name: NonEmptyStr
    # Defaults to the name.
    sort_name: NonEmptyStr | None = None
    disambiguation: str = ""
    type: ArtistType | None = None


class ArtistCreditNameIn(BaseModel):
    """One artist of a credit: an existing artist (``artist_id``) or a new one
    (``new_artist``), exactly one of the two."""

    artist_id: uuid.UUID | None = None
    new_artist: NewArtistIn | None = None
    # Defaults to the artist's name.
    credited_name: NonEmptyStr | None = None
    # The text after this artist, e.g. " feat. " or " & ".
    join_phrase: str = ""

    @model_validator(mode="after")
    def _one_artist(self) -> Self:
        if (self.artist_id is None) == (self.new_artist is None):
            raise ValueError("give exactly one of artist_id and new_artist")
        return self


ArtistCreditIn = Annotated[list[ArtistCreditNameIn], Field(min_length=1)]


class ArtistCreditNameRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    artist_id: uuid.UUID
    credited_name: str
    join_phrase: str


class ArtistCreditRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    names: list[ArtistCreditNameRead]


# Artists


class ArtistCreate(BaseModel):
    mbid: uuid.UUID | None = None
    name: NonEmptyStr
    # Defaults to the name.
    sort_name: NonEmptyStr | None = None
    # The name in its own script when ``name`` is a Latin-script rendering of it.
    original_name: NonEmptyStr | None = None
    disambiguation: str = ""
    type: ArtistType | None = None


class ArtistUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    mbid: uuid.UUID | MISSING | None = MISSING
    name: NonEmptyStr | MISSING = MISSING
    sort_name: NonEmptyStr | MISSING = MISSING
    original_name: NonEmptyStr | MISSING | None = MISSING
    disambiguation: str | MISSING = MISSING
    type: ArtistType | MISSING | None = MISSING


class ArtistRead(Read):
    mbid: uuid.UUID | None
    # Latin script where MusicBrainz has it ("Shinichi Atobe").
    name: str
    sort_name: str
    # The name in its own script when ``name`` is a Latin-script alias ("跡部進一"),
    # for a secondary line; null otherwise.
    original_name: str | None
    disambiguation: str
    # It has a note (``GET /notes/...``).
    has_note: bool
    type: ArtistType | None

    @computed_field
    @property
    def link(self) -> str:
        """The note link to this artist, with its name as display text."""
        return _link(EntityType.artist, self.id, self.mbid, self.name)


class ArtistCountsRead(BaseModel):
    # Release groups the artist is credited on, radio-only ones (``ep.radio``) left out.
    release_groups: int
    # Release groups the artist is credited on that are radio-only (albums an NTS import
    # added because the radio played a track of them).
    radio_only_release_groups: int
    # Recordings credited to the artist that are on no release group (loose tracks),
    # radio-only ones left out.
    loose_recordings: int
    # Loose recordings that are radio-only (known only from radio tracklists).
    radio_only_loose_recordings: int
    # Release groups not credited to the artist with a track whose recording is
    # (featured appearances, "Appears on"), radio-only ones left out.
    appearances: int
    # Such release groups that are radio-only.
    radio_only_appearances: int
    # Radio episodes that played something credited to the artist.
    radio_episodes: int


class ArtistDetail(ArtistRead):
    counts: ArtistCountsRead
    # Known only from radio tracklists (``ep.radio``): hidden from lists by default.
    radio_only: bool


class ArtistPositionRead(BaseModel):
    # Index of the artist's row in ``GET /artists`` (the list asked about).
    offset: int
    # The artist at ``offset``; null if ``offset`` is past the end of the list.
    id: uuid.UUID | None


# Release groups


class ReleaseGroupCreate(BaseModel):
    mbid: uuid.UUID | None = None
    release_mbid: uuid.UUID | None = None
    title: NonEmptyStr
    artist_credit: ArtistCreditIn
    type: ReleaseGroupType = ReleaseGroupType.album
    date: PartialDate | None = None
    barcode: NonEmptyStr | None = None


class ReleaseGroupUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    mbid: uuid.UUID | MISSING | None = MISSING
    release_mbid: uuid.UUID | MISSING | None = MISSING
    title: NonEmptyStr | MISSING = MISSING
    artist_credit: ArtistCreditIn | MISSING = MISSING
    type: ReleaseGroupType | MISSING = MISSING
    date: PartialDate | MISSING | None = MISSING
    barcode: NonEmptyStr | MISSING | None = MISSING


class ReleaseGroupRead(Read):
    mbid: uuid.UUID | None
    release_mbid: uuid.UUID | None
    title: str
    artist_credit: ArtistCreditRead
    type: ReleaseGroupType
    date: str | None
    barcode: str | None
    # It has a note (``GET /notes/...``).
    has_note: bool
    cover_uri: str | None = Field(exclude=True)

    @computed_field
    @property
    def cover_url(self) -> str | None:
        """Path of the cover image (``GET /covers/release-group/{id}``, with a version
        that changes with the image), if there is one."""
        return covers.image_url("release-group", self.id, self.cover_uri)

    @computed_field
    @property
    def link(self) -> str:
        """The note link to this release group, with its title as display text."""
        return _link(EntityType.release_group, self.id, self.mbid, self.title)


class PlayStateCountsRead(BaseModel):
    """How many tracks are in each ``PlayState``."""

    file: int
    slice: int
    radio_excerpt: int
    file_missing: int
    link_only: int
    no_source: int


class ArtistReleaseGroupRead(ReleaseGroupRead):
    """A release group in an artist's lists (``/artists/{id}/release-groups``,
    ``/appearances``)."""

    # Known only from radio (``ep.radio``): hidden unless ``include_radio_only``.
    radio_only: bool


class ReleaseGroupDetail(ReleaseGroupRead):
    # Known only from radio (``ep.radio``).
    radio_only: bool
    track_count: int
    disc_count: int
    # Sum of the tracks' recording lengths (those known).
    length_ms: int
    play_states: PlayStateCountsRead
    # The kinds of link the link-only tracks have (e.g. spotify), each once.
    link_kinds: list[SourceKind]


# Recordings


class RecordingCreate(BaseModel):
    mbid: uuid.UUID | None = None
    title: NonEmptyStr
    artist_credit: ArtistCreditIn
    length_ms: NonNegativeInt | None = None


class RecordingUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    mbid: uuid.UUID | MISSING | None = MISSING
    title: NonEmptyStr | MISSING = MISSING
    artist_credit: ArtistCreditIn | MISSING = MISSING
    length_ms: NonNegativeInt | MISSING | None = MISSING


class PreferredSourceWrite(BaseModel):
    """The source to play instead of the default choice: one of the recording's
    ``playable`` sources; null (or omitted): the default."""

    source_id: uuid.UUID | None = None


class RecordingRead(Read):
    mbid: uuid.UUID | None
    title: str
    artist_credit: ArtistCreditRead
    length_ms: int | None
    # The source chosen to play (``PUT /recordings/{id}/preferred-source``); null: the
    # default choice.
    preferred_source_id: uuid.UUID | None
    # It has a note (``GET /notes/...``) (a track's note is its recording's).
    has_note: bool
    # A radio tracklist entry is matched to it (``GET /recordings/{id}/radio-appearances``).
    played_on_radio: bool
    # A playlist holds it as a library item (``GET /playlists?recording_id=``).
    in_playlist: bool

    @computed_field
    @property
    def link(self) -> str:
        """The note link to this recording, with its title as display text."""
        return _link(EntityType.recording, self.id, self.mbid, self.title)


class RecordingTrackRead(Read):
    """A track of a recording, seen from the recording: with its release group."""

    disc: int
    position: int
    title: str | None
    release_group: ReleaseGroupRead


class PlaybackRead(BaseModel):
    """How to play a source: stream ``file_source_id`` (``stream_url``) and play
    ``start_ms`` to ``end_ms``.

    ``GET /sources/{id}/stream`` serves the whole file for any source that resolves to
    it; the client seeks. ``end_ms`` null means to the end of the file.
    """

    model_config = ConfigDict(from_attributes=True)

    source_id: uuid.UUID
    file_source_id: uuid.UUID
    start_ms: int
    end_ms: int | None
    # Length of the whole file, if known (the scale of a scrubber over the file).
    file_duration_ms: int | None
    # The file's container as a media type, the ``Content-Type`` its stream is served
    # with (audio/mpeg, audio/mp4, audio/flac, audio/ogg, audio/webm, ...), and its
    # audio codec as ffprobe names it (mp3, aac, alac, flac, opus, vorbis, ...; null if
    # not known). Enough to choose a decoder before fetching any of the file.
    media_type: str
    codec: str | None

    @computed_field
    @property
    def stream_url(self) -> str:
        """Path of the file's audio (``GET /api/sources/{file_source_id}/stream``)."""
        return f"{API_PREFIX}/sources/{self.file_source_id}/stream"


class LinkRead(BaseModel):
    """A link source: somewhere else the recording can be found."""

    source_id: uuid.UUID
    kind: SourceKind
    url: str


class RadioEpisodeTrackRefRead(BaseModel):
    """A radio episode track (``GET /radio/episodes/{episode_id}`` has it)."""

    episode_track_id: uuid.UUID
    episode_id: uuid.UUID


class PlayabilityRead(BaseModel):
    """How a recording plays here (``ep.playback.playabilities``)."""

    state: PlayState
    # What plays: for ``file``, ``slice`` and ``radio_excerpt``; for ``file_missing`` a
    # radio excerpt if there is one; null otherwise.
    playback: PlaybackRead | None
    # The radio episode track ``playback`` plays, if it is a radio excerpt.
    episode_track: RadioEpisodeTrackRefRead | None
    # The recording's oldest link (in any state; for ``link_only`` the one to open).
    link: LinkRead | None
    # ``file_missing``: the file source not found on disk.
    missing_file_source_id: uuid.UUID | None


class PlayableRecordingRead(RecordingRead):
    playability: PlayabilityRead
    # The cover of the oldest release group with a cover the recording is on; for a
    # recording on none, the picture embedded in its file of its own (its preferred
    # source if that is a file, else its oldest: ``GET /covers/recording/{id}``; before
    # the file was first read for one, the URL has no version and may be a 404); null
    # if none.
    cover_url: str | None


class RecordingDetail(PlayableRecordingRead):
    tracks: list[RecordingTrackRead]


# Tracks


class NewRecordingIn(BaseModel):
    """A recording created with the track."""

    title: NonEmptyStr
    # Defaults to the release group's credit.
    artist_credit: ArtistCreditIn | None = None
    length_ms: NonNegativeInt | None = None


class TrackCreate(BaseModel):
    """A track: of an existing recording (``recording_id``) or of a new one
    (``new_recording``), exactly one of the two."""

    release_group_id: uuid.UUID
    recording_id: uuid.UUID | None = None
    new_recording: NewRecordingIn | None = None
    disc: PositiveInt = 1
    # Defaults to after the last track of the disc.
    position: NonNegativeInt | None = None
    # Overrides the recording title on this release group.
    title: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _one_recording(self) -> Self:
        if (self.recording_id is None) == (self.new_recording is None):
            raise ValueError("give exactly one of recording_id and new_recording")
        return self


class TrackPlace(BaseModel):
    id: uuid.UUID
    disc: PositiveInt
    position: NonNegativeInt


class TrackOrderWrite(BaseModel):
    """Every track of the release group with its new disc and position."""

    tracks: list[TrackPlace]


class TrackUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    recording_id: uuid.UUID | MISSING = MISSING
    disc: PositiveInt | MISSING = MISSING
    position: NonNegativeInt | MISSING = MISSING
    title: NonEmptyStr | MISSING | None = MISSING


class TrackRead(Read):
    release_group_id: uuid.UUID
    disc: int
    position: int
    # The title on this release group, if it differs from the recording's.
    title: str | None
    recording: RecordingRead
    playability: PlayabilityRead


# Radio


class RadioShowUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    name: NonEmptyStr | MISSING = MISSING
    description: str | MISSING = MISSING


class RadioShowRead(Read):
    station: RadioStation
    slug: str
    name: str
    description: str
    image_uri: str | None = Field(exclude=True)

    @computed_field
    @property
    def image_url(self) -> str | None:
        """Path of the show's image (``GET /covers/radio-show/{id}``, versioned), if any."""
        return covers.image_url("radio-show", self.id, self.image_uri)

    @computed_field
    @property
    def link(self) -> str:
        """The note link to this show, with its name as display text."""
        return _link(EntityType.radio_show, self.id, None, self.name)


class RadioShowDetail(RadioShowRead):
    episode_count: int


class RadioEpisodeUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    name: NonEmptyStr | MISSING = MISSING
    description: str | MISSING = MISSING
    broadcast_at: AwareDatetime | MISSING | None = MISSING
    location: NonEmptyStr | MISSING | None = MISSING


class RadioEpisodeRead(Read):
    show_id: uuid.UUID
    slug: str
    name: str
    description: str
    broadcast_at: Timestamp | None
    location: str | None
    # The episode page.
    url: str
    # The episode's audio file (a ``file`` source); null if it was not downloaded.
    source_id: uuid.UUID | None
    image_uri: str | None = Field(exclude=True)

    @computed_field
    @property
    def image_url(self) -> str | None:
        """Path of the episode's image (``GET /covers/radio-episode/{id}``, versioned), if
        any."""
        return covers.image_url("radio-episode", self.id, self.image_uri)

    @computed_field
    @property
    def link(self) -> str:
        """The note link to this episode, with its name as display text."""
        return _link(EntityType.radio_episode, self.id, None, self.name)


class RadioEpisodeTrackState(StrEnum):
    # Matched to a recording the library has other than from radio.
    in_library = "in_library"
    # Matched to a recording known only from radio (this excerpt plays it).
    excerpt_only = "excerpt_only"
    not_matched = "not_matched"


class RadioEpisodeTrackRead(Read):
    """A radio episode track (a tracklist row): the station's text, the time range
    within the episode, and the recording it was matched to."""

    episode_id: uuid.UUID
    position: int
    # As given by the station.
    artist_text: str
    title_text: str
    # Within the episode (the slice ``source_id``); null if the station gave no time.
    start_ms: int | None
    end_ms: int | None
    offset_is_estimate: bool
    # The slice of the episode file that plays the track.
    source_id: uuid.UUID | None
    # The matched recording; null while unmatched.
    recording: RecordingRead | None
    # Cover of an album the matched recording is on (the oldest with one); for one on no
    # album, the picture embedded in its file (``GET /covers/recording/{id}``); null if
    # none.
    cover_url: str | None
    # Whether the library has the recording other than from radio (a file, or a slice
    # of an album file), and how to play that.
    in_library: bool
    library_playback: PlaybackRead | None
    # How to play the track within the episode.
    playback: PlaybackRead | None
    state: RadioEpisodeTrackState
    # How the last import's MusicBrainz lookup of the recording and its album went,
    # and what it found or why nothing (for people, not a stable format); ``accepted``
    # ("by hand: ...") when a person matched it; null for tracks imported before
    # lookups were recorded, and for unmatched tracks added by hand.
    musicbrainz_lookup: MusicBrainzLookup | None
    musicbrainz_lookup_detail: str
    # Written by hand (``POST /radio/episodes/{id}/tracks``), not the station's: imports
    # of the episode keep it.
    added_by_hand: bool


class RadioEpisodeDetail(RadioEpisodeRead):
    show: RadioShowRead
    # How to play the whole episode.
    playback: PlaybackRead | None
    # Length of the episode file, if known (the scrubber's scale; the last track may
    # have no end).
    duration_ms: int | None
    tracks: list[RadioEpisodeTrackRead]


class MusicBrainzArtistCreditIn(BaseModel):
    """One artist of a credit, by its MusicBrainz MBID."""

    mbid: uuid.UUID
    # Defaults to the library artist's name.
    credited_name: NonEmptyStr | None = None
    # The text after this artist, e.g. " feat. " or " & ".
    join_phrase: str = ""


def _one_match(
    recording_id: object, recording_mbid: object, release_mbid: object, artist_mbids: object
) -> None:
    """At most one of ``recording_id``, ``recording_mbid`` and ``artist_mbids``;
    ``release_mbid`` only with ``recording_mbid``."""
    given = [
        name
        for name, value in (
            ("recording_id", recording_id),
            ("recording_mbid", recording_mbid),
            ("artist_mbids", artist_mbids),
        )
        if value is not MISSING and value is not None
    ]
    if len(given) > 1:
        raise ValueError(f"give at most one of recording_id, recording_mbid, artist_mbids: {given}")
    if release_mbid is not MISSING and release_mbid is not None and "recording_mbid" not in given:
        raise ValueError("release_mbid needs recording_mbid")


class RadioEpisodeTrackCreate(BaseModel):
    """A tracklist entry written by hand (``ep.radio_entries``). What it is, resolved on
    MusicBrainz already (nothing is searched), at most one of: ``recording_mbid`` (with
    ``release_mbid``: that release is added, the entry is its track; without: the
    library recording with the MBID, else one imported from MusicBrainz),
    ``recording_id`` (a library recording), ``artist_mbids`` (only the artists are on
    MusicBrainz: a radio-only recording without MBID titled ``title_text``, credited
    to them; reused if one with that title and credit exists). None: unmatched."""

    artist_text: NonEmptyStr
    title_text: NonEmptyStr
    # Within the episode (ms). With a start the entry gets a slice of the episode file;
    # without an end it lasts until the next one (open-ended). Inside the file's length.
    start_ms: NonNegativeInt | None = None
    end_ms: PositiveInt | None = None
    offset_is_estimate: bool = False
    # 1-based: inserted there, the later entries move down; null or past the end: last.
    position: PositiveInt | None = None
    recording_id: uuid.UUID | None = None
    recording_mbid: uuid.UUID | None = None
    release_mbid: uuid.UUID | None = None
    # The artist credit in order (at least one).
    artist_mbids: Annotated[list[MusicBrainzArtistCreditIn], Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def _one_match(self) -> Self:
        _one_match(self.recording_id, self.recording_mbid, self.release_mbid, self.artist_mbids)
        return self


class RadioEpisodeTrackUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field.
    ``recording_mbid`` (with ``release_mbid``) and ``artist_mbids`` match the entry as
    in ``RadioEpisodeTrackCreate``; at most one of them and ``recording_id``."""

    artist_text: NonEmptyStr | MISSING = MISSING
    title_text: NonEmptyStr | MISSING = MISSING
    # 1-based: moved there, the entries in between move; past the end: last.
    position: PositiveInt | MISSING = MISSING
    # Another recording, or null: not matched.
    recording_id: uuid.UUID | MISSING | None = MISSING
    recording_mbid: uuid.UUID | MISSING = MISSING
    release_mbid: uuid.UUID | MISSING = MISSING
    artist_mbids: Annotated[list[MusicBrainzArtistCreditIn], Field(min_length=1)] | MISSING = (
        MISSING
    )
    # Within the episode. Changing the range clears ``offset_is_estimate`` unless given.
    start_ms: NonNegativeInt | MISSING = MISSING
    end_ms: PositiveInt | MISSING | None = MISSING
    offset_is_estimate: bool | MISSING = MISSING

    @model_validator(mode="after")
    def _one_match(self) -> Self:
        _one_match(self.recording_id, self.recording_mbid, self.release_mbid, self.artist_mbids)
        return self


class RadioAppearanceRead(BaseModel):
    """A recording played in a radio episode."""

    # The radio episode track.
    episode_track_id: uuid.UUID
    position: int
    start_ms: int | None
    end_ms: int | None
    offset_is_estimate: bool
    recording: RecordingRead
    episode: RadioEpisodeRead
    show: RadioShowRead
    # How to play the track within the episode; null if it has no time or the episode
    # no file.
    playback: PlaybackRead | None


# The review queue of radio entries' MusicBrainz near misses (``ep.match_review``)


class MatchCandidateRead(BaseModel):
    """A recording a radio entry may be, which its MusicBrainz lookup did not take
    without asking: a MusicBrainz recording (``recording_mbid``; also in the library if
    a recording there has the MBID) or a library recording (``recording_id``, with
    ``track_id`` if it is that track of an album)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    recording_mbid: uuid.UUID | None
    recording_id: uuid.UUID | None
    track_id: uuid.UUID | None
    title: str
    # The artist credit as text.
    artist_credit: str
    length_ms: int | None
    # The release accepting it adds as an album (``release_addable``), else one it is
    # on that says most about it (a compilation, a live album); null if none is known.
    release_mbid: uuid.UUID | None
    release_title: str | None
    # Release group types: "Album", "Album + Compilation", ...
    release_type: str | None
    # Partial date YYYY[-MM[-DD]].
    release_date: str | None
    release_addable: bool
    # Why it was not taken without asking; ``reason_detail`` says it for people.
    reason: MatchCandidateReason
    reason_detail: str
    # How it was found (a search, a fingerprint), for people.
    found_by: str
    # How well its title and artist fit the station's text, 0-100.
    score: float | None


class MatchReviewEntryRead(BaseModel):
    """A radio episode track whose MusicBrainz lookup left candidates to review."""

    episode_track_id: uuid.UUID
    position: int
    # As given by the station.
    artist_text: str
    title_text: str
    start_ms: int | None
    end_ms: int | None
    offset_is_estimate: bool
    # The recording the entry plays now (a radio-only one made from the station's text,
    # usually); null while unmatched.
    recording: RecordingRead | None
    episode: RadioEpisodeRead
    show: RadioShowRead
    # How to play the entry within the episode; null if it has no time or the episode
    # no file.
    playback: PlaybackRead | None
    musicbrainz_lookup: MusicBrainzLookup | None
    musicbrainz_lookup_detail: str
    # The open candidates, best first (empty once decided).
    candidates: list[MatchCandidateRead]


class MatchReviewAction(StrEnum):
    # The entry is the candidate ``candidate_id``.
    accept = "accept"
    # None of the open candidates is the entry.
    reject = "reject"
    # Search MusicBrainz's recordings for ``query``: the hits become candidates.
    search = "search"


class MatchReviewRequest(BaseModel):
    """A decision on a radio entry's candidates, or a search for more."""

    action: MatchReviewAction
    # ``accept``: the candidate.
    candidate_id: uuid.UUID | None = None
    # ``accept``: also add the album the recording is on (as an automatic match does);
    # false: only give the entry the recording (its MBID).
    album: bool = True
    # ``search``: plain text.
    query: str | None = None

    @model_validator(mode="after")
    def _check_action(self) -> Self:
        if self.action is MatchReviewAction.accept and self.candidate_id is None:
            raise ValueError("accept needs candidate_id")
        if self.action is MatchReviewAction.search and not (self.query or "").strip():
            raise ValueError("search needs a query")
        return self


# Playlists


class PlaylistCreate(BaseModel):
    name: NonEmptyStr


class PlaylistUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are."""

    name: NonEmptyStr | MISSING = MISSING


class PlaylistRead(Read):
    name: str
    item_count: int
    # Sum of the items' lengths (those known).
    length_ms: int
    # With a filter (``GET /playlists?recording_id=``, ``?episode_track_id=``): the items
    # that are the thing filtered by, in order (to remove them); empty otherwise.
    matching_item_ids: list[uuid.UUID] = []


class PlaylistItemKind(StrEnum):
    # A library track (``recording_id``): plays the way the recording plays.
    recording = "recording"
    # A radio episode track (``episode_track_id``): plays the track's slice of the
    # episode file only.
    episode_track = "episode_track"


class PlaylistRadioEpisodeTrackRead(BaseModel):
    """A radio episode track in a playlist, with its episode and show."""

    track: RadioEpisodeTrackRead
    episode: RadioEpisodeRead
    show: RadioShowRead


class PlaylistItemRead(Read):
    # 0-based index in the playlist.
    position: int
    kind: PlaylistItemKind
    # The recording (``recording``), or the one the episode track is matched to, if any;
    # with how it plays in the library.
    recording: PlayableRecordingRead | None
    # ``recording``: the track it was added from (its album), if any and still there.
    track_id: uuid.UUID | None
    release_group: ReleaseGroupRead | None
    # ``episode_track``: the radio episode track.
    episode_track: PlaylistRadioEpisodeTrackRead | None
    # To show: the recording's title (the track's, if it has its own) and credit, else
    # the station's text.
    title: str
    artist: str
    # ``recording``: the recording's length; ``episode_track``: the slice's, else the
    # matched recording's.
    length_ms: int | None
    # What plays: the recording's playability playback, or the track's slice; null if
    # it does not play.
    playback: PlaybackRead | None


class PlaylistDetail(PlaylistRead):
    items: list[PlaylistItemRead]


class PlaylistItemCreate(BaseModel):
    """An item: a recording (``recording_id`` and/or ``track_id``, the track of it on
    an album, whose recording it is when ``recording_id`` is omitted), or a radio
    episode track (``episode_track_id``)."""

    recording_id: uuid.UUID | None = None
    track_id: uuid.UUID | None = None
    episode_track_id: uuid.UUID | None = None
    # Insert before the item at this index; omitted (or past the end): append.
    position: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _one_thing(self) -> Self:
        recording = self.recording_id is not None or self.track_id is not None
        if recording == (self.episode_track_id is not None):
            raise ValueError("give a recording (recording_id, track_id) or an episode_track_id")
        return self


class PlaylistMusicBrainzItemCreate(BaseModel):
    """A track from MusicBrainz: its recording on a release, which is added to the
    library as metadata (the whole release, as ``POST /musicbrainz/import``)."""

    recording_mbid: uuid.UUID
    release_mbid: uuid.UUID
    # Insert before the item at this index; omitted (or past the end): append.
    position: NonNegativeInt | None = None


class PlaylistOrderWrite(BaseModel):
    """Every item of the playlist once, in the new order."""

    item_ids: list[uuid.UUID]


# External IDs


class ExternalIdCreate(BaseModel):
    # e.g. isrc, deezer, spotify, bandcamp, youtube, nts, acr
    scheme: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]*$")]
    value: NonEmptyStr


class ExternalIdRead(Read):
    entity_type: EntityType
    entity_id: uuid.UUID
    scheme: str
    value: str


# Sources

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class RecordingSourceCreate(BaseModel):
    """A source of the recording named in the path."""

    kind: SourceKind
    # ``ep://`` URI for file (``ep.repositories``; must exist), URL/URI for remote kinds,
    # omitted for slice.
    uri: NonEmptyStr | None = None
    parent_id: uuid.UUID | None = None
    # Slice only: range within the parent. No end: to the end of the parent.
    start_ms: NonNegativeInt | None = None
    end_ms: PositiveInt | None = None
    managed: bool = False
    # For file sources, codec/duration_ms/size are read from the file when omitted (and
    # always its media type).
    codec: NonEmptyStr | None = None
    duration_ms: NonNegativeInt | None = None
    size: NonNegativeInt | None = None
    sha256: Sha256 | None = None


class SourceCreate(RecordingSourceCreate):
    """A source of any recording, or of none (a container: an album or episode file)."""

    recording_id: uuid.UUID | None = None


class SourceUpdate(BaseModel):
    """Changes (PATCH): omitted fields stay as they are; ``null`` clears a nullable field."""

    kind: SourceKind | MISSING = MISSING
    uri: NonEmptyStr | MISSING | None = MISSING
    parent_id: uuid.UUID | MISSING | None = MISSING
    start_ms: NonNegativeInt | MISSING | None = MISSING
    end_ms: PositiveInt | MISSING | None = MISSING
    recording_id: uuid.UUID | MISSING | None = MISSING
    managed: bool | MISSING = MISSING
    codec: NonEmptyStr | MISSING | None = MISSING
    duration_ms: NonNegativeInt | MISSING | None = MISSING
    size: NonNegativeInt | MISSING | None = MISSING
    sha256: Sha256 | MISSING | None = MISSING


class SourceRead(Read):
    kind: SourceKind
    uri: str | None
    parent_id: uuid.UUID | None
    start_ms: int | None
    end_ms: int | None
    recording_id: uuid.UUID | None
    managed: bool
    # A file's container as a media type and its audio codec (``PlaybackRead``).
    media_type: str | None
    codec: str | None
    duration_ms: int | None
    size: int | None
    sha256: str | None
    # Stream facts of a file: sample rate (Hz), bits per sample (lossless formats),
    # bit rate (bit/s), channels.
    sample_rate: int | None
    bit_depth: int | None
    bit_rate: int | None
    channels: int | None
    # Null if the source does not resolve to a file (e.g. a remote-only link).
    playback: PlaybackRead | None = None


class SourceMoveRead(BaseModel):
    """A file source's move to where an import would put it now (``POST
    /sources/{id}/move``, ``ep.relocate``)."""

    # The file's URI before, and where it belongs (equal: already in place).
    old_uri: str
    new_uri: str
    # Whether the file was moved (false: a dry run, or already in place).
    moved: bool
    # Import jobs whose proposal named the file (their media paths were rewritten).
    import_job_ids: list[uuid.UUID]
    # Moved, but the old file could not be removed (it is still there).
    warnings: list[str]
    source: SourceRead


class SourceRole(StrEnum):
    """What a source of a recording is, as a way to play it."""

    # A file of the recording's own.
    file = "file"
    # A time range of a file shared with other recordings (single-file album).
    slice = "slice"
    # A radio episode track's range of the episode file.
    radio_excerpt = "radio_excerpt"
    # A link to elsewhere (not playable here).
    link = "link"


class FileRead(BaseModel):
    """The file a source plays from."""

    source_id: uuid.UUID
    # Its ``ep://`` URI: the repository it is in and its path there.
    uri: str
    # False if it is not there, or its repository is not configured.
    exists: bool
    media_type: str
    codec: str | None
    sample_rate: int | None
    bit_depth: int | None
    bit_rate: int | None
    channels: int | None
    duration_ms: int | None
    # In bytes.
    size: int | None


class SourceImportRead(Read):
    """The import job that added a source's file (``GET /imports/{id}`` has the rest)."""

    kind: ImportKind
    # The directory's ``ep://`` URI for ``folder``; the page URL for the other kinds.
    input: str
    # The repository whose watcher (or scan) queued it; null if queued by hand.
    repository: str | None
    state: JobState


class RadioSliceRead(BaseModel):
    """The radio episode track a slice plays."""

    episode_track_id: uuid.UUID
    episode: RadioEpisodeRead
    show: RadioShowRead
    offset_is_estimate: bool


class RecordingSourceRead(BaseModel):
    """A source of a recording, as the sources list shows it."""

    source: SourceRead
    role: SourceRole
    # Where it came from: its parent sources, nearest first (a file's download link).
    ancestors: list[SourceRead]
    # The file it plays from; null for links (and broken chains).
    file: FileRead | None
    # The import that added the file it plays from (or, for a source without a file,
    # the source itself); null for sources added by hand or by older imports.
    imported_by: SourceImportRead | None
    radio: RadioSliceRead | None
    # It resolves to a file, so it can be chosen to play (links cannot).
    playable: bool
    # The user chose it (``PUT /recordings/{id}/preferred-source``).
    preferred: bool
    # It is what plays when the recording is played: the preferred source if its file
    # is there, else the server's default choice (``PlayabilityRead.playback``). At most
    # one source of the list.
    will_play: bool


# Search and resolve


class EntityRead(BaseModel):
    """An artist, release group, recording, radio show or radio episode, as shown in
    lists of mixed types (search, link chips, backlinks, tags)."""

    type: EntityType
    id: uuid.UUID
    # Null for radio shows and episodes.
    mbid: uuid.UUID | None
    # Artist name, release group / recording title, or show / episode name.
    title: str
    # Artist disambiguation, the artist credit of a release group / recording, the
    # station of a show, the show of an episode.
    subtitle: str | None
    # A release group's cover; for a recording, the cover of a release group it is on
    # (on none: the picture embedded in its file, ``GET /covers/recording/{id}``); a
    # show's or episode's image.
    cover_url: str | None
    # Facts for a second line: a release group's type and date; a recording's length
    # and the (oldest) release group it is on; an episode's broadcast date (YYYY-MM-DD).
    release_group_type: ReleaseGroupType | None
    date: str | None
    length_ms: int | None
    release_group_title: str | None
    # For writing a link to it: the UUID to use (the MBID if there is one, else the
    # id), and the whole link with the title as display text.
    link_ref: uuid.UUID
    link: str


class RadioMatchRead(BaseModel):
    """Where a radio episode plays what the search matched."""

    # The radio episode track.
    episode_track_id: uuid.UUID
    recording: EntityRead
    start_ms: int | None
    offset_is_estimate: bool


class SearchHitRead(EntityRead):
    """A search hit."""

    # Higher is better; only comparable within one response. Null without a query
    # (everything with a tag).
    score: float | None
    # Release groups: their track count. Artists: their release groups and loose
    # recordings (``ArtistCountsRead``). Null for other types.
    track_count: int | None
    release_group_count: int | None
    loose_recording_count: int | None
    # Episodes found because they played a matching recording (or a track of a
    # matching release group): which episode track, and when.
    radio_match: RadioMatchRead | None


class ResolvedRead(BaseModel):
    type: EntityType
    id: uuid.UUID


# Notes, links, backlinks, tags


# How every text range in the API counts (field descriptions in the OpenAPI schema).
UTF16 = "UTF-16 code units, as NSString and NSRange count"


class TextRange(BaseModel):
    """A range of a text in UTF-16 code units (as NSString and NSRange count; an emoji
    outside the Basic Multilingual Plane counts 2), ``end`` exclusive. Every text range
    in the API is one of these."""

    start: NonNegativeInt = Field(description=f"Offset of the first character, in {UTF16}.")
    end: NonNegativeInt = Field(description=f"Offset after the last character, in {UTF16}.")


class NoteLinkRead(BaseModel):
    """A link in a note body, ``[[type:uuid|Display text]]``."""

    range: TextRange = Field(
        description=f"Where the whole ``[[...]]`` is in the note body, in {UTF16}."
    )
    # The link as written.
    raw: str
    target_type: EntityType
    # The UUID in the link (an MBID or an internal ID).
    ref: uuid.UUID
    # The display text (unescaped); null if the link has none.
    display_text: str | None
    # The entity it points at now; null if the link is broken (nothing has the UUID,
    # or the target was deleted).
    target: EntityRead | None


class NoteRead(BaseModel):
    """The note of an entity. An entity without a note has an empty one (``body`` "",
    ``updated_at`` null)."""

    entity_type: EntityType
    # The entity's internal ID.
    entity_id: uuid.UUID
    # Markdown.
    body: str
    # Send this back with the next save (``NoteWrite.base_updated_at``).
    updated_at: Timestamp | None
    links: list[NoteLinkRead]


class NoteWrite(BaseModel):
    # Markdown; empty (or blank) deletes the note.
    body: str
    # ``updated_at`` of the note this edit started from (null or omitted: from an empty
    # note; millisecond precision is enough). If the note changed since, the save is a
    # 409 with the current note.
    base_updated_at: AwareDatetime | None = None


class NoteConflictRead(BaseModel):
    """The note was changed (by another client) since the edit started."""

    detail: str
    current: NoteRead


class SnippetRead(BaseModel):
    """A piece of a note's text (links shown as their display text), with the parts to
    highlight."""

    text: str
    highlights: list[TextRange] = Field(
        description=f"The parts of ``text`` to highlight (offsets into ``text``, in {UTF16})."
    )


class BacklinkRead(BaseModel):
    """A note that links to the entity."""

    # The entity whose note it is.
    source: EntityRead
    note_updated_at: Timestamp
    # The line around each link to the entity, in the order of the note.
    snippets: list[SnippetRead]


class NoteSearchHitRead(BaseModel):
    """A note matching a full-text search."""

    # The entity whose note it is.
    source: EntityRead
    note_updated_at: Timestamp
    snippet: SnippetRead
    # Higher is better; only comparable within one response.
    rank: float


TagName = Annotated[
    str,
    AfterValidator(lambda name: " ".join(name.split())),
    StringConstraints(min_length=1, max_length=100),
]
"""A tag name: trimmed, inner whitespace collapsed."""


class TagRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    # How many entities have it.
    count: int


class TagAdd(BaseModel):
    # Found ignoring case, created if new.
    name: TagName


class TagUpdate(BaseModel):
    # A name another tag has (ignoring case) merges this tag into that one.
    name: TagName


class EntityDetailsRead(BaseModel):
    """What the detail panel shows for an entity, in one request: the same reads as
    ``GET /notes``, ``/entity-tags``, ``/backlinks`` and ``/…/radio-appearances``."""

    entity: EntityRead
    note: NoteRead
    tags: list[TagRead]
    backlinks: list[BacklinkRead]
    # For a recording, the episodes that played it; for an artist, the episodes that
    # played anything credited to them; for a release group, the episodes that played
    # any of its tracks; empty for radio shows and episodes.
    radio_appearances: list[RadioAppearanceRead]


# MusicBrainz


class MusicBrainzSearchType(StrEnum):
    artist = "artist"
    release = "release"
    recording = "recording"


class MusicBrainzHitRead(BaseModel):
    type: MusicBrainzSearchType
    mbid: uuid.UUID
    # Artist name, or release / recording title.
    title: str
    # The artist credit of a release or recording; null for artists.
    artist_credit: str | None
    disambiguation: str
    # Release date, or a recording's first release date.
    date: str | None
    # MusicBrainz relevance, 0-100.
    score: int | None
    # Releases: the Cover Art Archive's front cover of the release group (250 px wide;
    # a 404 if it has none), its type ("Album", "Album + Compilation", ...), country
    # and number of tracks.
    cover_url: str | None = None
    release_type: str | None = None
    country: str | None = None
    track_count: int | None = None
    # Releases and recordings: the users who listened to it (ListenBrainz; 0: nobody),
    # null for artists or if ListenBrainz did not answer.
    listener_count: int | None = None
    # What the library has with this MBID: the artist, the release group imported from
    # this release, the recording; null if none.
    library_id: uuid.UUID | None = None


class MusicBrainzTrackReleaseRead(BaseModel):
    """The release a track search hit is on, to add it from (``pick_release``)."""

    mbid: uuid.UUID
    title: str
    artist_credit: str
    date: str | None
    country: str | None
    release_group_mbid: uuid.UUID | None
    # "Album", "Album + Compilation", ...
    release_type: str | None
    track_count: int | None
    # The Cover Art Archive's front cover of the release group, 250 px wide (a 404 if it
    # has none).
    cover_url: str | None
    # The library's release group imported from this release, if any.
    library_release_group_id: uuid.UUID | None


class MusicBrainzTrackHitRead(BaseModel):
    """A recording found by ``GET /musicbrainz/tracks``, with the release to add it
    from."""

    mbid: uuid.UUID
    title: str
    artist_credit: str
    disambiguation: str
    length_ms: int | None
    # MusicBrainz relevance, 0-100.
    score: int | None
    # The release to add (``POST /playlists/{id}/items/musicbrainz``): a studio album,
    # EP or single (albums first, then the oldest), else the artist's own compilation,
    # else the oldest official release; one the library has the release group from
    # wins. Null if the recording is on no release.
    release: MusicBrainzTrackReleaseRead | None
    # The number of releases the search lists the recording on.
    release_count: int
    # ListenBrainz: the users who listened to the recording (0: nobody), null if
    # ListenBrainz did not answer.
    listener_count: int | None
    # The library recording with this MBID, if any.
    library_recording_id: uuid.UUID | None


class MusicBrainzImport(BaseModel):
    """What to add from MusicBrainz (metadata only): an artist, a release (as a release
    group with its tracks) or a recording."""

    type: MusicBrainzSearchType
    mbid: uuid.UUID


# Imports (the proposal and issue structure is ``ep.importers.proposal``)


class ImportCreate(BaseModel):
    kind: ImportKind
    # ``folder``: a directory's ``ep://`` URI (``GET /repositories``); ``bandcamp``: an
    # album or track page URL; ``youtube``: a video or playlist URL; ``nts``: an episode
    # page URL.
    input: NonEmptyStr


class LinkInfoRead(BaseModel):
    """What a URL is: the kind of link, the source kind it would be stored as, and the
    import that takes it (null: not importable). All null for an unknown URL."""

    link_kind: LinkKind | None
    source_kind: SourceKind | None
    import_kind: ImportKind | None
    # The canonical form (tracking parameters dropped), as imports and sources store it.
    url: str | None


class JobAction(StrEnum):
    """What the user can do with a job now."""

    # Answer its open issues: ``POST /imports/{id}/review``.
    review = "review"
    # Run it again from the start: ``POST /imports/{id}/retry``.
    retry = "retry"
    # Remove it from the inbox: ``POST /imports/{id}/dismiss``.
    dismiss = "dismiss"
    # Stop it (queued, running or waiting for proxy) and remove it:
    # ``POST /imports/{id}/cancel``.
    cancel = "cancel"


class ImportStep(StrEnum):
    """The user-facing steps of an import, in order; each covers pipeline stages."""

    # Fetching and resolving metadata (stages fetch, resolve).
    metadata = "metadata"
    # Matching against the library (match, propose).
    matching = "matching"
    # Downloading audio (download); skipped by imports that do not download.
    downloading = "downloading"
    # Writing to the library (apply).
    applying = "applying"


class ProgressRead(BaseModel):
    # The stage the job is in (or stopped in); null before it starts.
    stage: JobStage | None
    # The step that stage belongs to.
    step: ImportStep | None
    # Items of this stage done, out of ``total`` (null if not known yet).
    done: int
    total: int | None
    # How far the stage is, 0-1, counting the item in progress (a download) partly;
    # null if ``total`` is not known.
    fraction: float | None


class ImportCountsRead(BaseModel):
    # Incoming tracks (radio episode tracks included) that are not skipped.
    tracks: int
    # Open issues that are failures (download failed, unreadable file, fetch failed):
    # what a retry would try again.
    failed: int


class CreatedCountsRead(BaseModel):
    """Rows the last apply created."""

    artists: int
    release_groups: int
    recordings: int
    tracks: int
    sources: int
    # Of the recordings, those on no track (a loose track: a single video).
    loose_recordings: int


class IssueBriefRead(BaseModel):
    """An issue of a job, in brief (``Issue`` in the proposal has everything)."""

    id: str
    kind: IssueKind
    message: str


class ImportJobSummary(Read):
    kind: ImportKind
    input: str
    # URL inputs: what the link is.
    link_kind: LinkKind | None
    # The repository whose watcher (or scan) queued it; null if queued by hand.
    repository: str | None
    state: JobState
    progress: ProgressRead
    error: str | None
    # What is imported (the release, the loose track, or the radio episode) and its
    # artist credit (for an episode: the show), once the proposal is built; null before.
    title: str | None
    subtitle: str | None
    # The incoming cover or image: a URL elsewhere (before it is fetched) or a path on
    # this server (``/covers/...``, once imported); null if none or not known yet.
    cover_url: str | None
    # The first open issue (a blocking one if any), for a one-line summary; the
    # proposal (``GET /imports/{id}``) has them all.
    first_issue: IssueBriefRead | None
    # Issues waiting for an answer.
    open_issues: int
    counts: ImportCountsRead
    created: CreatedCountsRead
    # What the last apply created, to go to: release groups, then loose recordings,
    # then artists (none deleted since; none for jobs done before this was kept).
    created_entities: list[EntityRead]
    # A release conflict: the release group in the library that conflicts.
    existing: EntityRead | None
    # A queued job: the job it waits for (the running one, or the one queued before
    # it); null if it is next.
    waiting_for: uuid.UUID | None
    actions: list[JobAction]


class ImportsSummaryRead(BaseModel):
    """The import queue at a glance (cheap to poll)."""

    queued: int
    running: int
    # Bandcamp and YouTube jobs waiting for proxy: for an EP client to lend its
    # connection (``ep.relay``); they go on by themselves once one connects.
    waiting_for_proxy: int
    needs_review: int
    failed: int
    # Progress of the running job (``ProgressRead.fraction``); null if none runs.
    running_fraction: float | None
    # Watched repositories.
    watching: int
    # Radio entries with MusicBrainz candidates to review (``GET /match-review``).
    match_review: int
    # The latest change to any job: poll this, and reload the job list when it moves.
    changed_at: Timestamp | None


class ImportJobRead(ImportJobSummary):
    log: list[LogEntry]
    # What applying will do (or did), with every issue raised and its answer; null
    # before the job has run (or if it failed before building one).
    proposal: Proposal | None
    # Path of the audio of each incoming track that has a medium, by track key
    # (``GET /imports/{id}/stream?track_key=``, to preview it in review).
    stream_urls: dict[str, str]


class IssueAnswer(BaseModel):
    # ``Issue.id`` of one of the job's issues.
    issue_id: NonEmptyStr
    # One of the issue's ``choices``.
    choice: Choice
    # Required for ``pick_candidate``: the ``id`` of one of the issue's candidates or,
    # for an uncertain artist, release group or recording, of any library row of that
    # type (found by searching the library).
    candidate_id: uuid.UUID | None = None


class ReviewRequest(BaseModel):
    answers: Annotated[list[IssueAnswer], Field(min_length=1)]


# Repositories


class RepositoryStatus(StrEnum):
    # An import of a folder in it, queued by its watcher or a scan, is queued or running.
    importing = "importing"
    idle = "idle"


class RepositoryRead(BaseModel):
    """A configured repository (``ep.repositories``)."""

    name: str
    # The repository's own URI (``ep://<name>/``): what its files' URIs start with, and
    # a folder import's input for all of it.
    uri: str
    # EP downloads into it (exactly one is managed).
    managed: bool
    # The watcher imports new album folders in it.
    watched: bool
    # Folders that last changed before this are imported only by an explicit scan; null
    # until the watcher first watched it.
    baseline_at: Timestamp | None
    status: RepositoryStatus
    # When its watcher (or a scan) last queued an import.
    last_import_at: Timestamp | None


class RepositoryScan(BaseModel):
    # The ``ep://`` URI of a directory inside the repository to limit the scan to;
    # omitted: all of it.
    uri: NonEmptyStr | None = None


# The server


class LibraryCountsRead(BaseModel):
    # Artists shown by default, and those known only from radio (hidden by default).
    artists: int
    radio_only_artists: int
    # Release groups that are not radio-only, and those that are (``ep.radio``).
    release_groups: int
    radio_only_release_groups: int
    recordings: int
    tracks: int
    radio_shows: int
    radio_episodes: int


class ServerRead(BaseModel):
    version: str
    counts: LibraryCountsRead
    # Whether share links can be made (``EP_PUBLIC_URL`` is set: ``GET /share-links``).
    sharing: bool


# Links to other services


class ServiceLinkRead(BaseModel):
    """A link of an artist or release group to another service (``LinkService``)."""

    service: LinkService
    url: str
    # Wikipedia: the article's language code (``en``, ``de``, ...); null for the others.
    label: str | None


class RelayRead(BaseModel):
    """The relay (``ep.relay``): whether Bandcamp and YouTube requests go out through a
    connected EP client (``EP_RELAY``), and the names of the clients connected for it."""

    enabled: bool
    clients: list[str]
