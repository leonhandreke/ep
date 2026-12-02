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
the last import's MusicBrainz lookup). The entry's time range is its slice's
``start_ms``/``end_ms``.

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
