"""Give library artists their Latin-script name, once (a backfill for 8c04178).

Since 8c04178 a new artist whose MusicBrainz name is not in Latin script ("跡部進一") is
named by its Latin-script alias ("Shinichi Atobe") and keeps the MusicBrainz name as
``original_name``. This renames the artists imported before alike, by the rule of
``ep.importers.musicbrainz.fill_latin_name``: an artist with an MBID, no original name
and still the MusicBrainz name in another script takes its Latin-script alias, the old
name as original name (the sort name only if not in Latin script either). An artist
renamed in EP is left alone, a Latin-named one costs no request, a MusicBrainz failure
keeps the name; credits keep their credited names. One aliases lookup per candidate,
spaced by the MusicBrainz client's rate limit (one request a second).

In ``server/``, against the compose database (``--dry-run`` lists the renames and
writes nothing)::

    docker compose run --rm api python scripts/backfill_latin_artist_names.py --dry-run
    docker compose run --rm api python scripts/backfill_latin_artist_names.py

Each rename is committed as it is made, so an interrupted run can simply be run again.
"""

import argparse
from collections.abc import Callable

from sqlmodel import Session, col, select

from ep.db import get_engine
from ep.importers.musicbrainz import fill_latin_name_from_musicbrainz, may_need_latin_name
from ep.metadata.musicbrainz import MusicBrainz
from ep.models import Artist


def backfill(
    session: Session, musicbrainz: MusicBrainz, log: Callable[[str], None], *, dry_run: bool
) -> int:
    """Rename every library artist the rule applies to; ``log`` is told of each rename
    (and of each failed lookup). Commits each rename, or with ``dry_run`` rolls it back.
    Returns the number of artists renamed."""
    artists = session.exec(
        select(Artist)
        .where(col(Artist.mbid).is_not(None), col(Artist.original_name).is_(None))
        .order_by(col(Artist.name))
    ).all()
    candidates = [artist for artist in artists if may_need_latin_name(artist)]
    log(f"{len(candidates)} artists with an MBID named in another script")
    renamed = 0
    for artist in candidates:
        if fill_latin_name_from_musicbrainz(artist, musicbrainz, log):
            renamed += 1
        if dry_run:
            session.rollback()
        else:
            session.commit()
    log(f"{renamed} artists renamed" + (" (dry run: nothing written)" if dry_run else ""))
    return renamed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="list the renames, write nothing")
    args = parser.parse_args()
    with Session(get_engine(), expire_on_commit=False) as session, MusicBrainz() as musicbrainz:
        backfill(session, musicbrainz, print, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
