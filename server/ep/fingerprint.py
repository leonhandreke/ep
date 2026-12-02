"""Chromaprint fingerprints of a time range of an audio file (``fpcalc``), for AcoustID
lookups (``ep.metadata.acoustid``) of radio tracklist entries
(``ep.importers.radio_albums``).

A radio entry is a slice of the episode file; its edges are DJ talk-over and
crossfades, and its offset may be the station's estimate. ``windows`` picks the part of
the slice to fingerprint:

- a slice of at least ``LEAD_MS + WINDOW_MS``: ``WINDOW_MS`` (60 s) from ``LEAD_MS``
  (30 s) into it. AcoustID holds fingerprints of the first two minutes of each file, so
  a window must lie in the recording's first two minutes; this one does when the slice
  starts within 30 s of the recording;
- a shorter slice: its middle, half of it (at least ``MIN_WINDOW_MS``, at most
  ``WINDOW_MS``); a slice shorter than ``MIN_WINDOW_MS`` has none;
- a slice whose offset is the station's estimate (``offset_is_estimate``): two windows,
  ``WINDOW_MS`` from ``ESTIMATE_LEADS_MS`` (15 s and 60 s) into it, which together cover
  15 s to 2 minutes of it (looked up in one request), when it is long enough for both;
  else as above.

``fingerprint`` cuts the window with ``ffmpeg`` (raw 16-bit PCM on a pipe, nothing
written) and fingerprints it with ``fpcalc`` (Chromaprint; Debian package
``libchromaprint-tools``). Both must be on the ``PATH``.
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

# The default window: its length, and how far into the slice it starts.
WINDOW_MS = 60_000
LEAD_MS = 30_000
# Windows of a slice whose offset is an estimate start this far into it.
ESTIMATE_LEADS_MS = (15_000, 60_000)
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
    length = end_ms - start_ms
    if offset_is_estimate and length >= max(ESTIMATE_LEADS_MS) + WINDOW_MS:
        return [Window(start_ms + lead, WINDOW_MS) for lead in ESTIMATE_LEADS_MS]
    if length >= LEAD_MS + WINDOW_MS:
        return [Window(start_ms + LEAD_MS, WINDOW_MS)]
    window = min(WINDOW_MS, max(MIN_WINDOW_MS, length // 2))
    if window > length:
        return []
    return [Window(start_ms + (length - window) // 2, window)]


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
