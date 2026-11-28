"""Tags as responses (``TagRead``: with how many entities have each)."""

import uuid
from enum import StrEnum

from sqlalchemy import ColumnElement
from sqlmodel import Session, col, func, select

from ep.api.deps import Paging
from ep.api.schemas import TagRead
from ep.models import EntityTag, EntityType, Tag


class TagSort(StrEnum):
    """The order of a tag list."""

    # By name, ignoring case.
    name = "name"
    # Most used first (then by name).
    count = "count"


def tag_reads(
    session: Session,
    *where: ColumnElement[bool],
    page: Paging | None = None,
    sort: TagSort = TagSort.name,
) -> list[TagRead]:
    """Tags with their usage counts (one query)."""
    count = func.count(col(EntityTag.id))
    order = [func.lower(Tag.name), col(Tag.id)]
    if sort is TagSort.count:
        order.insert(0, count.desc())
    query = (
        select(Tag, count)
        .outerjoin(EntityTag, col(EntityTag.tag_id) == Tag.id)
        .where(*where)
        .group_by(col(Tag.id))
        .order_by(*order)
    )
    if page is not None:
        query = page.apply(session, query)
    return [TagRead(id=tag.id, name=tag.name, count=n) for tag, n in session.exec(query)]


def tag_read(session: Session, id: uuid.UUID) -> TagRead:
    [read] = tag_reads(session, col(Tag.id) == id)
    return read


def entity_tag_reads(
    session: Session, entity_type: EntityType, entity_id: uuid.UUID
) -> list[TagRead]:
    """The tags of an entity, by name, with their usage counts (one query)."""
    tagged = select(EntityTag.tag_id).where(
        EntityTag.entity_type == entity_type, EntityTag.entity_id == entity_id
    )
    return tag_reads(session, col(Tag.id).in_(tagged))
