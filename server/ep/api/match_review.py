"""The review queue of radio entries' MusicBrainz near misses (``ep.match_review``).

Nothing feeds the queue at the moment (radio stopped, by the user's decision; album
imports are meant to, later). ``GET /match-review`` lists the radio episode tracks with
open candidates (newest episode first, in tracklist order), each with the station's
text, its episode and show, how to play it, and its candidates (recording, artist,
length, the release accepting it would add or one it is on, why it was not taken, how
it was found). ``GET /imports/summary`` counts them (``match_review``).

``POST /match-review/{episode_track_id}`` decides, or searches for more:

- ``accept`` with ``candidate_id``: the entry gets the candidate's recording and,
  unless ``album`` is false, the album it is on, as an automatic match does (and the
  album's Cover Art Archive cover). 409 if the album conflicts with the library
  (nothing changed: accept with ``album: false`` to only set the recording);
- ``reject``: none of the open candidates is the entry; they are not offered or taken
  for it again;
- ``search`` with ``query``: a MusicBrainz recording search, its hits scored against
  the station's text become open candidates (first).

It answers with the entry as the queue shows it (no candidates once decided). A
candidate that is not open is a 422, a MusicBrainz failure a 502 (nothing changed).
"""

import uuid

from fastapi import APIRouter, HTTPException, status
from sqlmodel import col

from ep import covers
from ep.api.deps import (
    PAGED,
    MusicBrainzDep,
    PageDep,
    PopularityDep,
    SessionDep,
    SettingsDep,
    get_or_404,
)
from ep.api.errors import BAD_GATEWAY, CONFLICT, NOT_FOUND, unprocessable
from ep.api.reads.radio import match_review_query, match_review_reads
from ep.api.schemas import MatchReviewAction, MatchReviewEntryRead, MatchReviewRequest
from ep.match_review import AcceptConflict, NotOpen, accept, reject, search
from ep.metadata.musicbrainz import MusicBrainzError, MusicBrainzNotFound
from ep.models import RadioEpisodeTrack

router = APIRouter(prefix="/match-review", tags=["match-review"])


@router.get("", responses=PAGED)
def list_match_review(session: SessionDep, page: PageDep) -> list[MatchReviewEntryRead]:
    """Radio entries with MusicBrainz candidates to review, newest episode first."""
    tracks = session.exec(page.apply(session, match_review_query())).unique().all()
    return match_review_reads(session, tracks)


@router.post("/{episode_track_id}", responses=NOT_FOUND | CONFLICT | BAD_GATEWAY)
def review_match(
    episode_track_id: uuid.UUID,
    body: MatchReviewRequest,
    session: SessionDep,
    musicbrainz: MusicBrainzDep,
    popularity: PopularityDep,
    settings: SettingsDep,
) -> MatchReviewEntryRead:
    """Accept a candidate, reject them all, or search MusicBrainz for more (see the
    module docstring); returns the entry with its open candidates."""
    track = get_or_404(session, RadioEpisodeTrack, episode_track_id)
    accepted = None
    try:
        match body.action:
            case MatchReviewAction.accept:
                assert body.candidate_id is not None
                accepted = accept(
                    session, musicbrainz, track, body.candidate_id, body.album, popularity
                )
            case MatchReviewAction.reject:
                reject(track)
            case MatchReviewAction.search:
                assert body.query is not None
                search(session, musicbrainz, track, body.query.strip(), popularity)
    except NotOpen as e:
        session.rollback()
        raise unprocessable(("candidate_id",), str(e), str(body.candidate_id)) from None
    except AcceptConflict as e:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e
    except MusicBrainzNotFound as e:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"not on MusicBrainz (any more): {e}") from e
    except MusicBrainzError as e:
        session.rollback()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from e
    session.commit()
    if accepted is not None and accepted.release_group is not None:
        assert accepted.release is not None
        covers.add_release_front_cover(
            accepted.release_group, accepted.release, musicbrainz, settings
        )
        session.commit()
    query = match_review_query(col(RadioEpisodeTrack.id) == episode_track_id)
    track = session.exec(query.execution_options(populate_existing=True)).unique().one()
    return match_review_reads(session, [track])[0]
