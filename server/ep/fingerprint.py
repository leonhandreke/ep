"""Chromaprint fingerprints of a time range of an audio file (``fpcalc``), for AcoustID
lookups (``ep.metadata.acoustid``) of radio tracklist entries, YouTube videos and
folder albums (``ep.importers.fingerprints``).

A radio entry is a slice of the episode file; its edges are DJ talk-over and
crossfades, and its offset may be the station's estimate. AcoustID holds fingerprints of
the first two minutes of each file and matches a lookup against them from their start:
a window from the middle of a song finds nothing (on production, 60 s from 30 s into the
slice matched 0 of 10 entries whose recording was known; from the slice's start, 3 of
10 at scores 0.86-0.88). ``windows`` picks the part of the slice to fingerprint:

- from the slice's start, ``WINDOW_MS`` (2 minutes) or the whole slice if shorter; a
  slice shorter than ``MIN_WINDOW_MS`` has none;
- a slice whose offset is the station's estimate (``offset_is_estimate``): also a
  second window from ``ESTIMATE_LEAD_MS`` (15 s) into it, in case the song starts later
  than the station says (both looked up in one request).

``fingerprint`` cuts the window with ``ffmpeg`` (raw 16-bit PCM on a pipe, nothing
written) and fingerprints it with ``fpcalc`` (Chromaprint; Debian package
``libchromaprint-tools``). Both must be on the ``PATH``.
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

# The longest window: AcoustID holds the first two minutes of each recording.
WINDOW_MS = 120_000
# The second window of a slice whose offset is an estimate starts this far into it.
ESTIMATE_LEAD_MS = 15_000
# Shorter windows are not fingerprinted (too little to identify a recording by).
MIN_WINDOW_MS = 15_000
# Seconds ffmpeg and fpcalc may take for one window.
TIMEOUT = 120.0
_RATE = 44100
_CHANNELS = 2


class FingerprintError(Exception):
    """The window could not be fingerprinted (the file, ffmpeg or fpcalc)."""


class FingerprintToolMissing(FingerprintError):
    """``ffmpeg`` or ``fpcalc`` is not installed."""


@dataclass(frozen=True)
class Window:
    """A time range of the file to fingerprint, in ms."""

    start_ms: int
    length_ms: int

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.length_ms

    def __str__(self) -> str:
        return f"{_clock(self.start_ms)}-{_clock(self.end_ms)}"


def windows(start_ms: int, end_ms: int, offset_is_estimate: bool = False) -> list[Window]:
    """The windows to fingerprint of a slice from ``start_ms`` to ``end_ms`` (see the
    module docstring); empty if it is too short."""
    leads = (0, ESTIMATE_LEAD_MS) if offset_is_estimate else (0,)
    result = []
    for lead in leads:
        length = min(WINDOW_MS, end_ms - start_ms - lead)
        if length >= MIN_WINDOW_MS:
            result.append(Window(start_ms + lead, length))
    return result


def fingerprint(path: Path, window: Window) -> str:
    """The Chromaprint fingerprint (compressed, base64, as AcoustID takes it) of the
    window of the audio file; FingerprintError if it cannot be made."""
    cut = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{window.start_ms / 1000:.3f}",
        "-t",
        f"{window.length_ms / 1000:.3f}",
        "-i",
        str(path),
        "-vn",
        "-ac",
        str(_CHANNELS),
        "-ar",
        str(_RATE),
        "-f",
        "s16le",
        "-",
    ]
    calc = [
        "fpcalc",
        "-format",
        "s16le",
        "-rate",
        str(_RATE),
        "-channels",
        str(_CHANNELS),
        "-length",
        str(-(-window.length_ms // 1000)),
        "-json",
        "-",
    ]
    return _parse(run_pipeline(cut, calc), path, window)


def run_pipeline(cut: list[str], calc: list[str]) -> str:
    """Run ``cut | calc`` and return what ``calc`` printed (tests replace it)."""
    try:
        with subprocess.Popen(cut, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as ffmpeg:
            assert ffmpeg.stdout is not None
            try:
                result = subprocess.run(
                    calc, stdin=ffmpeg.stdout, capture_output=True, text=True, timeout=TIMEOUT
                )
            finally:
                ffmpeg.stdout.close()
                try:
                    ffmpeg.wait(timeout=TIMEOUT)
                except subprocess.TimeoutExpired:
                    ffmpeg.kill()
                    raise
            ffmpeg_error = ffmpeg.stderr.read().decode(errors="replace") if ffmpeg.stderr else ""
    except FileNotFoundError as e:
        raise FingerprintToolMissing(f"not installed: {e.filename}") from e
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FingerprintError(f"{cut[0]} | {calc[0]}: {e}") from e
    if ffmpeg.returncode != 0:
        raise FingerprintError(f"ffmpeg failed: {ffmpeg_error.strip()[:300]}")
    if result.returncode != 0:
        raise FingerprintError(f"fpcalc failed: {result.stderr.strip()[:300]}")
    return result.stdout


def _parse(output: str, path: Path, window: Window) -> str:
    try:
        value = json.loads(output)["fingerprint"]
    except (ValueError, KeyError, TypeError) as e:
        raise FingerprintError(f"fpcalc: unexpected output for {path.name} {window}") from e
    if not isinstance(value, str) or not value:
        raise FingerprintError(f"fpcalc: no fingerprint for {path.name} {window}")
    return value


def _clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"
