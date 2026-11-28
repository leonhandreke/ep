"""Sources as responses (``SourceRead``: the row, how it plays, its host path)."""

from ep.api.schemas import PlaybackRead, SourceRead
from ep.host_paths import to_host
from ep.models import Source, SourceKind
from ep.playback import Playback
from ep.settings import Settings


def source_read(source: Source, playback: Playback | None, settings: Settings) -> SourceRead:
    """A source with how to play it (``try_resolve``, or ``resolve_where_flagged`` for lists)."""
    host_path = to_host(source.uri, settings) if source.kind is SourceKind.file else None
    return SourceRead.model_validate(source).model_copy(
        update={
            "playback": playback and PlaybackRead.model_validate(playback),
            "host_path": host_path,
        }
    )
