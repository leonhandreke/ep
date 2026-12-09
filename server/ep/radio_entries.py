"""Radio tracklist entries written by hand (``POST /radio/episodes/{id}/tracks``, ``PATCH``
and ``DELETE /radio/episode-tracks/{id}``): a tracklist for an episode whose station has
none (many Mixcloud uploads), or corrections to one.

An entry has the text a person gives (artist, title), an optional time range (with a
start it gets a ``slice`` of the episode file, as the importers' entries do; without an
end it is open-ended; ``ep.radio.change_episode_track`` checks the range against the
file) and a position (inserted there, the later entries move down; default: the end).
What it is, the caller says, resolved on MusicBrainz already (nothing is searched):

- a MusicBrainz recording, optionally on a given release (``ep.match_review.
  match_by_mbid``: the release is added as a release group, as accepting a review
  candidate adds one);
- a library recording (``recording_id``);
- only its artists on MusicBrainz (an unreleased track): ``match_artists`` credits a
  radio-only standalone recording without MBID, titled as the entry, to the library's
  artists with those MBIDs, else to artists imported from MusicBrainz by MBID
  (``ep.importers.musicbrainz.import_artist``), as an import makes a new recording of a
  clear miss; a radio-only recording with the same normalised title and credit (no
  MBID) is reused rather than made again;
- nothing: unmatched (``recording_id`` null).

A match by hand sets the lookup outcome to ``accepted`` ("by hand: ..."): imports of
the episode again keep the recording and do not look the entry up
(``ep.importers.radio_albums``); un-matching (``recording_id: null``) clears an
``accepted`` outcome, so that the next import matches the entry again.

Entries added by hand (``added_by_hand``) are not the station's: imports of the episode
again (``ep.importers.radio_episodes``) neither match, look up, change nor remove them,
and keep each after as many of the station's entries as it was after before. Station
entries edited by hand stay the station's: their text, position or deletion are the
station's again at the next import (their recording and range stay, as long as the
text is the station's).

Deleting an entry deletes its slice and its recording if that was radio-only and no
entry plays it any more (``ep.radio.delete_unused_recordings``); the later entries move
up. Positions change through ``ep.radio.renumber`` (the unique (episode, position)).
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from pydantic import MISSING
from sqlmodel import Session, col, func, select

from ep.credits import CreditPart, get_or_create_artist_credit
from ep.importers.musicbrainz import import_artist
from ep.match_review import NotOnMusicBrainz, clear_candidates
from ep.metadata.musicbrainz import MusicBrainz, MusicBrainzNotFound
from ep.models import (
    Artist,
    MusicBrainzLookup,
    RadioEpisode,
    RadioEpisodeTrack,
    Recording,
)
from ep.radio import (
    change_episode_track,
    delete_unused_recordings,
    delete_unused_slices,
    radio_only_ids,
    radio_only_recording,
    renumber,
)


@dataclass(frozen=True)
class MusicBrainzCreditPart:
    """One artist of a credit, by MusicBrainz artist MBID."""

    mbid: uuid.UUID
    # None: the library artist's name.
    credited_name: str | None = None
    join_phrase: str = ""


def add_entry(
    session: Session,
    episode: RadioEpisode,
    artist_text: str,
    title_text: str,
    position: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    offset_is_estimate: bool = False,
) -> RadioEpisodeTrack:
    """A new unmatched entry added by hand at ``position`` (1-based; None or past the
    end: the last), with a slice when ``start_ms`` is given (``RangeError``). Flushes."""
    tracks = _in_order(episode.tracks)
    track = RadioEpisodeTrack(
        episode_id=episode.id,
        position=-(len(tracks) + 1),  # parked until renumbered
        artist_text=artist_text,
        title_text=title_text,
        added_by_hand=True,
    )
    track.episode = episode
    session.add(track)
    index = len(tracks) if position is None else min(position - 1, len(tracks))
    renumber(session, [*tracks[:index], track, *tracks[index:]])
    if start_ms is not None or end_ms is not None:
        change_episode_track(
            session,
            track,
            start_ms=start_ms if start_ms is not None else MISSING,
            end_ms=end_ms,
        )
    track.offset_is_estimate = offset_is_estimate
    session.flush()
    return track


def move_entry(session: Session, track: RadioEpisodeTrack, position: int) -> None:
    """Move the entry to ``position`` (1-based; past the end: the last). Flushes."""
    others = _in_order(other for other in track.episode.tracks if other.id != track.id)
    index = min(position - 1, len(others))
    renumber(session, [*others[:index], track, *others[index:]])


def change_text(
    track: RadioEpisodeTrack,
    artist_text: str | MISSING = MISSING,
    title_text: str | MISSING = MISSING,
) -> None:
    """New artist and/or title text; candidates found for the old text go, as when an
    import finds other text at the entry's place."""
    artist = track.artist_text if artist_text is MISSING else artist_text
    title = track.title_text if title_text is MISSING else title_text
    if (artist, title) != (track.artist_text, track.title_text):
        clear_candidates(track)
    track.artist_text, track.title_text = artist, title


def match_recording(
    session: Session, track: RadioEpisodeTrack, recording_id: uuid.UUID | None
) -> None:
    """The entry is this library recording (by hand: outcome ``accepted``), or none (an
    ``accepted`` outcome is cleared: imports match it again)."""
    change_episode_track(session, track, recording_id)
    if recording_id is not None:
        recording = session.get_one(Recording, recording_id)
        track.musicbrainz_lookup = MusicBrainzLookup.accepted
        track.musicbrainz_lookup_detail = (
            f"by hand: {recording.title} — {recording.artist_credit.name}, in the library"
        )
    elif track.musicbrainz_lookup is MusicBrainzLookup.accepted:
        track.musicbrainz_lookup, track.musicbrainz_lookup_detail = None, ""


def match_artists(
    session: Session,
    musicbrainz: MusicBrainz,
    track: RadioEpisodeTrack,
    parts: Sequence[MusicBrainzCreditPart],
) -> Recording:
    """The entry is a recording MusicBrainz does not have, by artists it has: a
    radio-only standalone recording without MBID titled as the entry, credited to the
    library artists with these MBIDs (else imported from MusicBrainz by MBID); an
    existing such recording with the same normalised title and credit is reused.
    Raises ``NotOnMusicBrainz`` (field ``artist_mbids``) and the MusicBrainz client's
    errors. Flushes."""
    credit_parts = []
    for part in parts:
        artist = session.exec(select(Artist).where(Artist.mbid == part.mbid)).first()
        if artist is None:
            try:
                mb_artist = musicbrainz.get_artist(part.mbid)
            except MusicBrainzNotFound as e:
                raise NotOnMusicBrainz("artist_mbids", str(e), str(part.mbid)) from e
            artist = import_artist(session, mb_artist, musicbrainz)
            session.flush()
        credit_parts.append(CreditPart(artist, part.credited_name or artist.name, part.join_phrase))
    credit = get_or_create_artist_credit(session, credit_parts)
    session.flush()
    recording = session.exec(
        select(Recording)
        .where(
            Recording.artist_credit_id == credit.id,
            col(Recording.mbid).is_(None),
            col(Recording.title_normalized) == func.ep_normalize(track.title_text),
            radio_only_recording(col(Recording.id)),
        )
        .order_by(col(Recording.created_at), col(Recording.id))
    ).first()
    if recording is None:
        recording = Recording(title=track.title_text, artist_credit_id=credit.id)
        session.add(recording)
        session.flush()
    change_episode_track(session, track, recording.id)
    track.musicbrainz_lookup = MusicBrainzLookup.accepted
    track.musicbrainz_lookup_detail = (
        f"by hand: {recording.title} — {credit.name}, no MusicBrainz recording"
    )
    session.flush()
    return recording


def delete_entry(session: Session, track: RadioEpisodeTrack) -> None:
    """Delete the entry, its slice and its recording if that was radio-only and no
    entry plays it any more; the later entries move up. Flushes."""
    episode = track.episode
    radio_only = radio_only_ids(session, [track.recording_id] if track.recording_id else [])
    slices = [track.source_id] if track.source_id is not None else []
    rest = _in_order(other for other in episode.tracks if other.id != track.id)
    session.delete(track)
    session.flush()
    session.expire(episode, ["tracks"])
    delete_unused_slices(session, slices)
    delete_unused_recordings(session, radio_only)
    renumber(session, rest)


def _in_order(tracks: Iterable[RadioEpisodeTrack]) -> list[RadioEpisodeTrack]:
    return sorted(tracks, key=lambda track: track.position)


__all__ = [
    "MusicBrainzCreditPart",
    "add_entry",
    "change_text",
    "delete_entry",
    "match_artists",
    "match_recording",
    "move_entry",
]
