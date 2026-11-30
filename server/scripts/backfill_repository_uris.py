"""One-off: rewrite the file paths stored before repositories (migration 0016) as
``ep://`` URIs of the configured repositories (``ep.repositories``).

Rewrites ``source.uri`` (file sources), ``release_group.cover_uri``,
``radio_show.image_uri``, ``radio_episode.image_uri``, ``import_job.input`` (folder
jobs), the paths in import proposals (media, file covers, fetched radio images), and the
watch dir paths migration 0016 carried over as ``repository_state.name`` and
``import_job.repository``. Proposal keys stay as they are (opaque, and consistent within
their proposal). A value that already is a URI is left alone, so running it twice
changes nothing.

Paths are mapped lexically (no file system access): a path under a repository's
``path`` becomes its URI. Any path under no repository aborts the run (nothing is
written) and is listed. Run with the settings the server runs with, after ``alembic
upgrade head``::

    EP_REPOSITORIES='{"library": {...}, "music": {...}}' \\
        uv run python scripts/backfill_repository_uris.py --dry-run
"""

import argparse
import sys
from collections import Counter
from typing import Any

from sqlalchemy import create_engine, text

from ep.repositories import NotInRepository, uri_of
from ep.settings import get_settings

# (table, column, extra condition)
COLUMNS = [
    ("source", "uri", "kind = 'file'"),
    ("release_group", "cover_uri", "true"),
    ("radio_show", "image_uri", "true"),
    ("radio_episode", "image_uri", "true"),
    ("import_job", "input", "kind = 'folder'"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="report, write nothing")
    args = parser.parse_args()
    settings = get_settings()
    unmatched: list[str] = []
    changed: Counter[str] = Counter()

    def convert(value: str | None, what: str) -> str | None:
        if value is None or value.startswith("ep://"):
            return value
        try:
            uri = uri_of(value, settings)
        except NotInRepository:
            unmatched.append(f"{what}: {value}")
            return value
        changed[what] += 1
        return uri

    def name_of(path: str | None, what: str) -> str | None:
        """A watch dir's path as carried over by 0016: the repository at that path."""
        if path is None or path in settings.repositories:
            return path
        name = next((n for n, r in settings.repositories.items() if str(r.path) == path), None)
        if name is None:
            unmatched.append(f"{what}: {path} (no repository at this path)")
            return path
        changed[what] += 1
        return name

    engine = create_engine(settings.database_url)
    with engine.begin() as connection:
        for table, column, where in COLUMNS:
            rows = connection.execute(
                text(f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL AND {where}")
            ).all()
            for id, value in rows:
                new = convert(value, f"{table}.{column}")
                if new != value:
                    connection.execute(
                        text(f"UPDATE {table} SET {column} = :new WHERE id = :id"),
                        {"new": new, "id": id},
                    )
        for id, proposal in connection.execute(
            text("SELECT id, proposal FROM import_job WHERE proposal IS NOT NULL")
        ).all():
            new = _proposal(proposal, convert)
            if new != proposal:
                connection.execute(
                    text("UPDATE import_job SET proposal = CAST(:p AS jsonb) WHERE id = :id"),
                    {"p": _json(new), "id": id},
                )
        for id, repository in connection.execute(
            text("SELECT id, repository FROM import_job WHERE repository IS NOT NULL")
        ).all():
            new = name_of(repository, "import_job.repository")
            if new != repository:
                connection.execute(
                    text("UPDATE import_job SET repository = :new WHERE id = :id"),
                    {"new": new, "id": id},
                )
        for id, name in connection.execute(text("SELECT id, name FROM repository_state")).all():
            new = name_of(name, "repository_state.name")
            if new != name:
                connection.execute(
                    text("UPDATE repository_state SET name = :new WHERE id = :id"),
                    {"new": new, "id": id},
                )
        for what, n in sorted(changed.items()):
            print(f"{what}: {n} rewritten")
        if unmatched:
            print(f"{len(unmatched)} value(s) in no repository; nothing written:", file=sys.stderr)
            for line in unmatched:
                print(f"  {line}", file=sys.stderr)
            connection.rollback()
            return 1
        if args.dry_run:
            print("dry run: nothing written")
            connection.rollback()
    return 0


def _proposal(proposal: dict[str, Any], convert: Any) -> dict[str, Any]:
    """The proposal with its paths as URIs: media paths, file covers, radio images."""
    import copy

    new = copy.deepcopy(proposal)
    for medium in new.get("media") or []:
        medium["path"] = convert(medium.get("path"), "proposal media path")
    for release in new.get("releases") or []:
        cover = release.get("cover")
        if cover and cover.get("kind") == "file":
            cover["path"] = convert(cover.get("path"), "proposal file cover")
    radio = new.get("radio") or {}
    for part in ("show", "episode"):
        image = (radio.get(part) or {}).get("image")
        if image:
            image["path"] = convert(image.get("path"), f"proposal radio {part} image")
    return new


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())
