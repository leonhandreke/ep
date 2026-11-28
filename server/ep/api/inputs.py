"""Request input checked (422 at the offending field) and turned into what the server
stores, shared by several routers."""

from pathlib import Path

from ep.api.errors import unprocessable
from ep.media_roots import is_within_media_roots
from ep.settings import Settings


def check_folder_input(path_text: str, settings: Settings, loc: tuple[str, ...]) -> Path:
    path = Path(path_text)
    if not path.is_absolute():
        raise unprocessable(loc, "an absolute path is required", path_text, "value_error")
    if not is_within_media_roots(path, settings.media_roots):
        raise unprocessable(loc, "must be under one of the media roots", path_text, "value_error")
    if not path.is_dir():
        raise unprocessable(loc, "not a directory", path_text, "value_error")
    return path
