"""Reading the review queue of radio entries' MusicBrainz near misses: which entries
are in it and their open candidates (``ep.match_review`` makes the decisions).

Only the models: the API's read side uses these without the import machinery.
"""

from sqlalchemy import ColumnElement, exists
from sqlmodel import Session, col, func, select

from ep.models import MatchCandidate, MatchCandidateState, RadioEpisodeTrack


def open_candidates(track: RadioEpisodeTrack) -> list[MatchCandidate]:
    return [c for c in track.candidates if c.state is MatchCandidateState.open]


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
