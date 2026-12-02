"""Radio: shows, episodes and their tracklists (see docs/history/backend.md, "Radio").

Kept apart from the catalogue: a tracklist entry keeps the station's raw artist and
title text, and points at the recording it was matched to (``recording_id``, null while
unmatched) and at the ``slice`` source that plays it within the episode file
(``source_id``, null if the station gave no time for it). Recordings only known from
radio tracklists are hidden from browse lists by default (``ep.radio``).

Show and episode names have generated ``*_normalized`` columns with trigram indexes,
like the catalogue's titles, for ``/search``.

Tables: ``radio_show`` (station + slug unique), ``radio_episode`` (URL unique;
``source_id`` is the episode's audio file), ``radio_episode_track`` (position, the
station's raw artist/title text, the matched ``recording_id`` or null, the ``slice``
source that plays the entry or null, whether the time is an estimate, the outcome of
the last import's MusicBrainz lookup), ``match_candidate`` (a recording an entry may be
that its lookup did not take without asking, open until a person accepts or rejects
it: ``ep.match_review``). The entry's time range is its slice's ``start_ms``/``end_ms``.

``Recording.played_on_radio`` (some tracklist entry is matched to it) is a column
property like ``has_note``: a correlated ``EXISTS`` on ``radio_episode_track.recording_id``
(indexed) in the statement that loads the recording.
"""

import uuid
from datetime import datetime
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import column_property
from sqlmodel import Field, Relationship, col

from ep.models.base import Base
from ep.models.catalogue import Recording, enum_column, normalized, trigram_index
from ep.models.source import Source


class RadioStation(StrEnum):
    nts = "nts"


class MusicBrainzLookup(StrEnum):
    """The outcome of the last MusicBrainz lookup of a radio entry's recording and album
    (``ep.importers.radio_albums``)."""

    # Not looked up: its recording is on a library release group already.
    in_library = "in_library"
    # Not looked up: no MBID, no ISRC, and its artist or title is unknown.
    not_searchable = "not_searchable"
    # MusicBrainz could not be asked (busy, down): looked up again later.
    unavailable = "unavailable"
    # No search found anything.
    no_hits = "no_hits"
    # Hits, none of which is the entry (the detail says why: score, title, artist,
    # numbers, duration).
    rejected = "rejected"
    # Its recording is found (or several fit), but on no release to add.
    no_album = "no_album"
    # Nothing taken, but its audio's fingerprint (AcoustID) matches recordings whose
    # title or artist do not fit the station's text: the detail names them (candidates
    # for a review; ``ep.importers.radio_albums``).
    fingerprint_mismatch = "fingerprint_mismatch"
    # Its recording and an album to add are found.
    album = "album"
    # Its recording is on another pressing of an album in the library: the entry is the
    # library album's track of the same song (the detail says how it is the same: its
    # work, or its title and length; ``ep.importers.radio_albums``).
    same_song = "same_song"
    # A person picked one of its candidates (``ep.match_review``): later imports keep it.
    accepted = "accepted"
    # A person said none of its candidates is it (``ep.match_review``): those are not
    # offered again; a later lookup may still find others.
    dismissed = "dismissed"


class MatchCandidateState(StrEnum):
    """Where a match candidate is in the review (``ep.match_review``)."""

    # Waiting for a person.
    open = "open"
    # A person picked it: the entry is its recording.
    accepted = "accepted"
    # A person said the entry is not it: never offered or taken for the entry again.
    rejected = "rejected"


class MatchCandidateReason(StrEnum):
    """Why a candidate was not taken without asking (``ep.importers.radio_albums``)."""

    # MusicBrainz scored the search hit below ``MIN_SEARCH_SCORE``.
    score = "score"
    # The title fits the station's text only partly.
    title = "title"
    # The artist fits the station's text only partly.
    artist = "artist"
    # The title has other numbers ("Part 2" for "Part 1").
    numbers = "numbers"
    # Much longer than the entry played.
    duration = "duration"
    # It fits, as do others: none is surely the entry's.
    ambiguous = "ambiguous"
    # The only one that fits, but on no official release that is not live or a DJ mix
    # (a song's live and DJ-mix recordings share its title).
    unsure = "unsure"
    # The audio's fingerprint matches it (AcoustID), its title or artist do not fit.
    fingerprint = "fingerprint"
    # Found by a person's search (``POST /match-review/{id}``).
    searched = "searched"
    # The entry's recording is on another pressing of an album the library has (or the
    # job adds); this track of it may be the same song, but not surely (only its title
    # fits, a medley's first part of another length, or several tracks fit).
    same_song = "same_song"
    # The library has the recording MusicBrainz found as another recording than the
    # entry's: they are not merged without asking, as both have files (or the entry's
    # has another MBID). Accepting re-points the entry to the library recording.
    duplicate = "duplicate"


class RadioShow(Base, table=True):
    __tablename__ = "radio_show"
    __table_args__ = (
        sa.UniqueConstraint("station", "slug"),
        trigram_index("radio_show", "name_normalized"),
    )

    station: RadioStation = Field(sa_type=enum_column(RadioStation))
    # The station's identifier for the show (NTS: the show alias in its URL).
    slug: str
    name: str
    name_normalized: str = normalized("name")
    description: str = ""
    # From the station, stored as covers are (``ep.covers``): an ``ep://`` URI.
    image_uri: str | None = None

    episodes: list[RadioEpisode] = Relationship(
        back_populates="show",
        sa_relationship_kwargs={"order_by": "[RadioEpisode.broadcast_at.desc(), RadioEpisode.id]"},
    )


class RadioEpisode(Base, table=True):
    __tablename__ = "radio_episode"
    __table_args__ = (
        # Also serves "the episodes of a show".
        sa.UniqueConstraint("show_id", "slug"),
        trigram_index("radio_episode", "name_normalized"),
    )

    show_id: uuid.UUID = Field(foreign_key="radio_show.id")
    # The station's identifier for the episode (NTS: the episode alias in its URL).
    slug: str
    name: str
    name_normalized: str = normalized("name")
    description: str = ""
    broadcast_at: datetime | None = Field(default=None, sa_type=sa.DateTime(timezone=True))
    location: str | None = None
    # From the station, stored as covers are (``ep.covers``): an ``ep://`` URI.
    image_uri: str | None = None
    # The episode's audio file (a ``file`` source; the tracklist's slices point into it).
    source_id: uuid.UUID | None = Field(default=None, foreign_key="source.id")
    # The episode page.
    url: str = Field(unique=True)

    show: RadioShow = Relationship(back_populates="episodes")
    source: Source | None = Relationship()
    tracks: list[RadioEpisodeTrack] = Relationship(
        back_populates="episode",
        cascade_delete=True,
        sa_relationship_kwargs={"order_by": "RadioEpisodeTrack.position"},
    )


class RadioEpisodeTrack(Base, table=True):
    __tablename__ = "radio_episode_track"
    __table_args__ = (sa.UniqueConstraint("episode_id", "position"),)

    episode_id: uuid.UUID = Field(foreign_key="radio_episode.id", ondelete="CASCADE")
    position: int
    # As given by the station.
    artist_text: str
    title_text: str
    # The matched recording; null while unmatched. Indexed: a recording's radio
    # appearances, "is this recording radio-only".
    recording_id: uuid.UUID | None = Field(default=None, foreign_key="recording.id", index=True)
    # The slice of the episode file that plays it. Indexed: "is this source a radio slice".
    source_id: uuid.UUID | None = Field(default=None, foreign_key="source.id", index=True)
    # The time range is the station's estimate, not a detected position.
    offset_is_estimate: bool = False
    # The outcome of the last import's MusicBrainz lookup, and what it found or why not
    # (null: imported before lookups were recorded).
    musicbrainz_lookup: MusicBrainzLookup | None = Field(
        default=None, sa_type=enum_column(MusicBrainzLookup)
    )
    musicbrainz_lookup_detail: str = ""

    episode: RadioEpisode = Relationship(back_populates="tracks")
    recording: Recording | None = Relationship()
    source: Source | None = Relationship()
    # Every candidate, open or decided (``ep.match_review``), in order.
    candidates: list[MatchCandidate] = Relationship(
        back_populates="episode_track",
        cascade_delete=True,
        passive_deletes=True,
        sa_relationship_kwargs={"order_by": "[MatchCandidate.rank, MatchCandidate.id]"},
    )


class MatchCandidate(Base, table=True):
    """A recording a radio entry may be that its MusicBrainz lookup did not take
    without asking (a near miss), for a person to accept or reject
    (``ep.match_review``). It is a MusicBrainz recording (``recording_mbid``, possibly
    also in the library) or a library recording (``recording_id``; ``track_id`` when it
    is that track of a library album); the other fields say what to show of it."""

    __tablename__ = "match_candidate"
    __table_args__ = (sa.UniqueConstraint("episode_track_id", "recording_mbid"),)

    # Indexed by the unique constraint.
    episode_track_id: uuid.UUID = Field(foreign_key="radio_episode_track.id", ondelete="CASCADE")
    # Order among the entry's candidates (best first).
    rank: int = 0
    state: MatchCandidateState = Field(
        default=MatchCandidateState.open, sa_type=enum_column(MatchCandidateState), index=True
    )
    reason: MatchCandidateReason = Field(sa_type=enum_column(MatchCandidateReason))
    # Why, for people ("artist fits 82"; not a stable format).
    reason_detail: str = ""
    # How it was found ("search by title and artist", "by fingerprint at 0:30-1:30,
    # score 0.93", "your search: ...").
    found_by: str = ""
    # How well title and artist fit the station's text (0-100); null if not scored.
    score: float | None = None
    recording_mbid: uuid.UUID | None = None
    recording_id: uuid.UUID | None = Field(
        default=None, foreign_key="recording.id", ondelete="CASCADE", index=True
    )
    track_id: uuid.UUID | None = Field(
        default=None, foreign_key="track.id", ondelete="CASCADE", index=True
    )
    title: str
    # The artist credit as text.
    artist_credit: str = ""
    length_ms: int | None = None
    # The release accepting it would add as an album (``release_addable``), else the
    # one it is on that says most about it (a compilation, a live album); all null if
    # none is known.
    release_mbid: uuid.UUID | None = None
    release_title: str | None = None
    # "Album", "Album + Compilation", "Single + Live", ...
    release_type: str | None = None
    # Partial date YYYY[-MM[-DD]].
    release_date: str | None = None
    release_addable: bool = False

    episode_track: RadioEpisodeTrack = Relationship(back_populates="candidates")


# An alias correlated with nothing but the recording: statements that already select
# from ``radio_episode_track`` (tracklists) would otherwise correlate it away.
_entry = sa.table("radio_episode_track", sa.column("recording_id")).alias()
# Declarative mapping: a property assigned to the class is mapped.
setattr(  # noqa: B010
    Recording,
    "played_on_radio",
    column_property(
        sa.exists().where(_entry.c.recording_id == col(Recording.id)).correlate_except(_entry)
    ),
)
