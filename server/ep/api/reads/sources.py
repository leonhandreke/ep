"""Sources as responses (``SourceRead``: the row and how it plays)."""

from ep.api.schemas import PlaybackRead, SourceRead
from ep.models import Source
from ep.playback import Playback
from ep.settings import Settings


def source_read(source: Source, playback: Playback | None, settings: Settings) -> SourceRead:
    """A source with how to play it (``try_resolve``, or ``resolve_where_flagged`` for lists)."""
    return SourceRead.model_validate(source).model_copy(
        update={"playback": playback and PlaybackRead.model_validate(playback)}
    )
