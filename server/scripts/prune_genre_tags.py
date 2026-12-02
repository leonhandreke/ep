"""Remove the MusicBrainz genres few people voted for from release groups imported
before imports left them out (``ep.importers.musicbrainz.voted_genres``).

Imports used to tag a new release group with every genre of its MusicBrainz release
group and release, so "Abbey Road" got trance and house (one vote each, against 25 for
rock). For each release group with a release MBID and tags, this looks the release up
again and removes the tags named like a genre ``voted_genres`` leaves out (and none
keeps), if they were added with the release group (within ``IMPORT_WINDOW`` of its
creation: tags added by hand later stay). A tag left on nothing afterwards is deleted.
One MusicBrainz request per release group::

    docker compose exec -T api python scripts/prune_genre_tags.py --dry-run
    docker compose exec -T api python scripts/prune_genre_tags.py

One-off: delete it once it has run on the live database.
"""

import argparse
import uuid
from collections import defaultdict
from datetime import timedelta

from sqlmodel import Session, col, select

from ep.db import get_engine
from ep.importers.musicbrainz import voted_genres
from ep.metadata.musicbrainz import PATIENT, MusicBrainz, MusicBrainzNotFound
from ep.models import EntityTag, EntityType, ReleaseGroup, Tag

IMPORT_WINDOW = timedelta(minutes=1)


def prune(session: Session, musicbrainz: MusicBrainz) -> list[str]:
    """Remove the left-out genre tags (see the module docstring) and the tags left on
    nothing; flushes, does not commit. Returns what it did, a line per release group
    and a summary."""
    rows = session.exec(
        select(ReleaseGroup, EntityTag, Tag)
        .join(EntityTag, col(EntityTag.entity_id) == ReleaseGroup.id)
        .join(Tag, col(Tag.id) == EntityTag.tag_id)
        .where(
            EntityTag.entity_type == EntityType.release_group,
            col(ReleaseGroup.release_mbid).is_not(None),
        )
        .order_by(col(ReleaseGroup.title), col(ReleaseGroup.id))
    ).all()
    imported: dict[uuid.UUID, list[tuple[EntityTag, Tag]]] = defaultdict(list)
    release_groups: dict[uuid.UUID, ReleaseGroup] = {}
    for release_group, entity_tag, tag in rows:
        if entity_tag.created_at - release_group.created_at <= IMPORT_WINDOW:
            release_groups[release_group.id] = release_group
            imported[release_group.id].append((entity_tag, tag))

    lines: list[str] = []
    touched: set[uuid.UUID] = set()
    removed = 0
    for id, tags in imported.items():
        release_group = release_groups[id]
        assert release_group.release_mbid is not None
        try:
            release = musicbrainz.get_release(release_group.release_mbid)
        except MusicBrainzNotFound:
            lines.append(f"skipped {release_group.title!r} ({id}): release not on MusicBrainz")
            continue
        lists = [release.genres]
        if release.release_group is not None:
            lists.append(release.release_group.genres)
        every = {genre.name.casefold() for genres in lists for genre in genres}
        kept = {name.casefold() for genres in lists for name in voted_genres(genres)}
        gone = [(row, tag) for row, tag in tags if tag.name.casefold() in every - kept]
        if not gone:
            continue
        lines.append(
            f"{release_group.title!r} ({id}): {', '.join(sorted(t.name for _, t in gone))}"
        )
        for row, tag in gone:
            touched.add(tag.id)
            session.delete(row)
            removed += 1
    session.flush()

    unused = [
        tag
        for tag in session.exec(select(Tag).where(col(Tag.id).in_(touched))).all()
        if session.exec(select(EntityTag.id).where(EntityTag.tag_id == tag.id)).first() is None
    ]
    for tag in unused:
        session.delete(tag)
    session.flush()
    lines.append(
        f"{removed} tags removed, {len(imported)} release groups looked up; tags left on "
        f"nothing, deleted: {', '.join(sorted(t.name for t in unused)) or 'none'}"
    )
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="only print what would go")
    args = parser.parse_args()
    with Session(get_engine()) as session, MusicBrainz(retry=PATIENT) as musicbrainz:
        for line in prune(session, musicbrainz):
            print(line, flush=True)
        if args.dry_run:
            session.rollback()
            print("dry run: nothing changed")
        else:
            session.commit()


if __name__ == "__main__":
    main()
