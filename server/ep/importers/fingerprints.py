"""AcoustID lookups of fingerprints of audio files, or of time ranges of them, for a job.

What is fingerprinted is an ``AudioSlice``: a time range of a medium (a radio entry's
slice of the episode file, or a whole file). ``ep.fingerprint`` picks its windows and
fingerprints them (``ffmpeg``, ``fpcalc``); ``ep.metadata.acoustid`` looks them up, all
windows of a slice in one request. ``Fingerprints`` asks for a medium's file only when
the first slice of it is fingerprinted (the radio importer downloads the episode then:
``ep.importers.framework.download_early``), and remembers each lookup for the job.

Fingerprinting is off for the rest of the job once ``fpcalc`` or ``ffmpeg`` is missing,
AcoustID refuses the key or cannot be asked (after the client's retries); a medium
without a file is not fingerprinted again. Each is said once in the job's log. How the
recordings a fingerprint matches are taken is ``ep.importers.recordings``' concern.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ep import fingerprint
from ep.importers.proposal import LogLevel
from ep.metadata.acoustid import (
    INVALID_API_KEY,
    USER_KEY_REQUIRED,
    AcoustId,
    AcoustIdArtist,
    AcoustIdError,
    AcoustIdRecording,
    AcoustIdReleaseGroup,
    AcoustIdResult,
    AcoustIdUnavailable,
)
from ep.metadata.musicbrainz import MBArtist, MBArtistCreditPart, MBRecording, MBReleaseGroup


@dataclass(frozen=True)
class AudioSlice:
    """A time range of a medium to fingerprint (``medium``: the key ``Fingerprints``
    asks for its file by). ``end_ms`` None: its end is not known (not fingerprinted);
    ``offset_is_estimate``: the range's start is a guess (a second window a little
    later, ``ep.fingerprint.windows``)."""

    medium: str
    start_ms: int
    end_ms: int | None
    offset_is_estimate: bool = False


@dataclass(frozen=True)
class Fingerprinted:
    """An AcoustID lookup of a slice: how it was made (its windows), the tracks it
    matched, or what went wrong (``problem``: then no results)."""

    how: str
    results: list[AcoustIdResult] = field(default_factory=list)
    problem: str | None = None


class Fingerprints:
    """AcoustID lookups of the fingerprints of slices of media, for a job.

    ``audio``: the file of a medium (by its key), asked for once, when its first slice
    is fingerprinted (it may download it); None if there is none. ``log``: the job's
    log. See the module docstring for when fingerprinting is off."""

    def __init__(
        self,
        acoustid: AcoustId,
        audio: Callable[[str], Path | None],
        log: Callable[[str, LogLevel], None],
    ) -> None:
        self.acoustid = acoustid
        self._audio = audio
        self._paths: dict[str, Path | None] = {}
        self._log = log
        # Why fingerprinting is off for the rest of the job (None: it is on).
        self.off: str | None = None
        self._found: dict[AudioSlice, Fingerprinted | None] = {}

    def lookup(self, piece: AudioSlice | None) -> Fingerprinted | None:
        """The AcoustID lookup of the slice (once a job); None if there is none (or
        fingerprinting was off before, or its medium has no file)."""
        if piece is None or not self._on(piece):
            return None
        if piece not in self._found:
            self._found[piece] = self._lookup(piece)
        return self._found[piece]

    def _on(self, piece: AudioSlice) -> bool:
        return self.off is None and self._paths.get(piece.medium, True) is not None

    def _lookup(self, piece: AudioSlice) -> Fingerprinted | None:
        how = "by fingerprint"
        if piece.end_ms is None:
            return Fingerprinted(how, problem="no fingerprint: the slice has no end")
        windows = fingerprint.windows(piece.start_ms, piece.end_ms, piece.offset_is_estimate)
        if not windows:
            return Fingerprinted(how, problem="no fingerprint: the slice is too short")
        how = f"by fingerprint at {', '.join(map(str, windows))}"
        if piece.medium not in self._paths:
            self._paths[piece.medium] = self._audio(piece.medium)
        path = self._paths[piece.medium]
        if path is None:
            why = "no file to fingerprint"
            self._log(f"no fingerprints of {piece.medium}: {why}", LogLevel.warning)
            return Fingerprinted(how, problem=why)
        try:
            prints = [fingerprint.fingerprint(path, window) for window in windows]
        except fingerprint.FingerprintToolMissing as e:
            return self._turn_off(how, str(e))
        except fingerprint.FingerprintError as e:
            return Fingerprinted(how, problem=f"no fingerprint: {e}")
        duration_s = max(1, round((piece.end_ms - piece.start_ms) / 1000))
        try:
            results = self.acoustid.lookup(prints, duration_s)
        except AcoustIdUnavailable as e:
            return self._turn_off(how, f"AcoustID unavailable: {e}")
        except AcoustIdError as e:
            if e.code in (INVALID_API_KEY, USER_KEY_REQUIRED):
                return self._turn_off(how, f"AcoustID refused the lookup: {e}")
            return Fingerprinted(how, problem=f"AcoustID: {e}")
        return Fingerprinted(how, results)

    def _turn_off(self, how: str, why: str) -> Fingerprinted:
        self.off = why
        self._log(f"fingerprints off for this import: {why}", LogLevel.warning)
        return Fingerprinted(how, problem=why)


def as_mb_recording(recording: AcoustIdRecording) -> MBRecording | None:
    """An AcoustID recording as MusicBrainz's (None without title or artists)."""
    if not recording.title or not recording.artists:
        return None
    return MBRecording(
        id=recording.id,
        title=recording.title,
        length=round(recording.duration * 1000) if recording.duration else None,
        artist_credit=_mb_credit(recording.artists),
    )


def as_mb_release_group(group: AcoustIdReleaseGroup) -> MBReleaseGroup:
    return MBReleaseGroup(
        id=group.id,
        title=group.title,
        primary_type=group.type,
        secondary_types=group.secondarytypes,
        artist_credit=_mb_credit(group.artists),
    )


def _mb_credit(artists: Iterable[AcoustIdArtist]) -> list[MBArtistCreditPart]:
    return [
        MBArtistCreditPart(
            name=artist.name,
            joinphrase=artist.joinphrase,
            artist=MBArtist(id=artist.id, name=artist.name, sort_name=artist.name),
        )
        for artist in artists
    ]
