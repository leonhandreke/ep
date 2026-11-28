"""Turning a match result into a target for the incoming item: the automatic match, new,
or what the user answered to the issue raised for an uncertain match.
"""

import uuid

from ep.importers.framework.context import PICK_ANY, JobContext
from ep.importers.proposal import (
    SKIP,
    UNDECIDED,
    CandidateType,
    Choice,
    ExistingTarget,
    Issue,
    IssueCandidate,
    IssueKind,
    Subject,
    Target,
    issue_id,
)
from ep.matching import Decision, MatchResult
from ep.matching.match import likely
from ep.models import Artist, Base, Recording, ReleaseGroup


def _label(entity: Base) -> str:
    match entity:
        case Artist():
            return entity.name + (f" ({entity.disambiguation})" if entity.disambiguation else "")
        case ReleaseGroup() | Recording():
            return f"{entity.title} — {entity.artist_credit.name}"
    raise TypeError(entity)


def existing(entity: Base) -> ExistingTarget:
    return ExistingTarget(id=entity.id, label=_label(entity))


def _issue_candidate(entity: Base, score: float) -> IssueCandidate:
    match entity:
        case Artist():
            type, title, subtitle = CandidateType.artist, entity.name, entity.disambiguation
            detail = f"MusicBrainz {entity.mbid}" if entity.mbid else None
        case ReleaseGroup():
            type, title, subtitle = (
                CandidateType.release_group,
                entity.title,
                entity.artist_credit.name,
            )
            detail = entity.date
        case Recording():
            type, title, subtitle = CandidateType.recording, entity.title, entity.artist_credit.name
            detail = _length(entity.length_ms)
        case _:
            raise TypeError(entity)
    return IssueCandidate(
        type=type,
        id=entity.id,
        title=title,
        subtitle=subtitle or None,
        detail=detail or None,
        score=round(score, 1),
    )


def _length(ms: int | None) -> str | None:
    if ms is None:
        return None
    seconds = round(ms / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def decide[T: Base](
    ctx: JobContext,
    result: MatchResult[T],
    *,
    kind: IssueKind,
    subject: Subject,
    new: Target,
    can_skip: bool,
    taken: set[uuid.UUID] | None = None,
    blocking: bool = True,
) -> Target:
    """The target for a match result: the automatic match, ``new``, or what the user
    answered to the issue raised for an uncertain match (UNDECIDED while open).

    ``taken``: library rows already used by other incoming items of this job: they are
    not candidates (if the automatic match is one, the others need review).
    ``blocking``: whether the issue, while open, holds up the job (``Issue.blocking``).
    """
    decision = result.decision
    if taken and any(c.entity.id in taken for c in result.candidates):
        candidates = [c for c in result.candidates if c.entity.id not in taken]
        decision = Decision.needs_review if candidates else Decision.new
        result = MatchResult(decision, candidates)
    target: Target
    if decision is Decision.auto_match:
        target = existing(result.candidates[0].entity)
    elif decision is Decision.new:
        target = new
    else:
        what = {
            IssueKind.uncertain_artist: "artist",
            IssueKind.uncertain_release_group: "release group",
            IssueKind.uncertain_recording: "recording",
        }[kind]
        issue = Issue(
            id=issue_id(kind, subject.key),
            kind=kind,
            message=f"Is {subject.label!r} one of these {what}s in the library, or new?",
            subject=subject,
            candidates=[_issue_candidate(c.entity, c.score) for c in result.candidates],
            choices=[*issue_choices(result), *([Choice.skip] if can_skip else [])],
            blocking=blocking,
        )
        answer = ctx.raise_issue(issue)
        if answer is None:
            return UNDECIDED
        match answer.choice:
            case Choice.pick_candidate:
                entity = next(
                    (c.entity for c in result.candidates if c.entity.id == answer.candidate_id),
                    None,
                ) or ctx.session.get_one(PICK_ANY[kind], answer.candidate_id)
                target = existing(entity)
            case Choice.create_new:
                target = new
            case _:
                target = SKIP
    if taken is not None and isinstance(target, ExistingTarget):
        taken.add(target.id)
    return target


def issue_choices[T: Base](result: MatchResult[T]) -> list[Choice]:
    """``pick_candidate`` and ``create_new``, the more likely first (``Issue.choices``):
    picking the best candidate if it is a likely match (``ep.matching.match.likely``:
    an artist of the same normalised name, a recording or release group scoring at
    least ``LIKELY_MATCH_SCORE``), else a new entity. Most incoming items that need
    review are new: look-alikes are rarely the same."""
    if likely(result.candidates):
        return [Choice.pick_candidate, Choice.create_new]
    return [Choice.create_new, Choice.pick_candidate]
