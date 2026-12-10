"""Time ranges of audio files, cut out by ffmpeg without re-encoding (``-c copy``) and
streamed as they are written: a track of a single-file album, a radio entry. Used by the
Subsonic API (``ep.subsonic.stream``) and shared links (``ep.api.share``).

A cut is written into a container that can be written as a stream and says the cut's
length: the codec decides which (``transmux_format``). A copied cut starts at a packet
boundary: Opus up to half a second early. A whole file is not cut (``is_whole_file``):
it is sent as it is, with HTTP Range.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

from fastapi.responses import StreamingResponse

from ep.playback import Playback

CHUNK = 64 * 1024


@dataclass(frozen=True)
class TransmuxFormat:
    # ffmpeg's muxer name, the media type and file extension of its output.
    muxer: str
    media_type: str
    suffix: str


_TRANSMUX = {
    "mp3": TransmuxFormat("mp3", "audio/mpeg", "mp3"),
    "aac": TransmuxFormat("adts", "audio/aac", "aac"),
    # Ogg FLAC: a raw FLAC stream's header would keep the whole file's length (ffmpeg
    # cannot go back to rewrite it in a pipe).
    "flac": TransmuxFormat("ogg", "audio/ogg", "oga"),
    "opus": TransmuxFormat("ogg", "audio/ogg", "opus"),
    "vorbis": TransmuxFormat("ogg", "audio/ogg", "ogg"),
}
# Anything else (ALAC, PCM, a file not probed): Matroska takes every codec.
_MATROSKA = TransmuxFormat("matroska", "audio/x-matroska", "mka")


def transmux_format(codec: str | None) -> TransmuxFormat:
    return _TRANSMUX.get(codec or "", _MATROSKA)


def is_whole_file(playback: Playback) -> bool:
    return playback.start_ms == 0 and playback.end_ms is None


def cut_command(path: Path, playback: Playback, start_ms: int) -> list[str]:
    """ffmpeg writing the playback's range from ``start_ms`` (absolute, in the file) to
    its standard output, without re-encoding, in ``transmux_format(playback.codec)``."""
    fmt = transmux_format(playback.codec)
    args = ["-ss", f"{start_ms / 1000:.3f}"]
    if playback.end_ms is not None:
        args += ["-to", f"{playback.end_ms / 1000:.3f}"]
    return [
        "ffmpeg", "-nostdin", "-v", "error", *args, "-i", str(path),
        "-map", "0:a:0", "-c", "copy", "-map_metadata", "-1", "-f", fmt.muxer, "pipe:1",
    ]  # fmt: skip


def cut_response(
    path: Path, playback: Playback, start_ms: int, headers: dict[str, str] | None = None
) -> StreamingResponse:
    """The cut (``cut_command``), streamed as ffmpeg writes it (no Range, no length)."""
    command = cut_command(path, playback, start_ms)
    media_type = transmux_format(playback.codec).media_type
    return StreamingResponse(_run(command), media_type=media_type, headers=headers)


async def _run(command: list[str]) -> AsyncIterator[bytes]:
    """ffmpeg's output as it comes; killed when the client goes away."""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert process.stdout is not None
    try:
        while chunk := await process.stdout.read(CHUNK):
            yield chunk
        await process.wait()
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
