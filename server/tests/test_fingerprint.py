"""Fingerprints of radio slices (``ep.fingerprint``) and the AcoustID client
(``ep.metadata.acoustid``)."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from ep import fingerprint
from ep.fingerprint import Window, windows
from ep.metadata import acoustid
from ep.metadata.acoustid import AcoustId, AcoustIdError, AcoustIdUnavailable
from ep.metadata.musicbrainz import RateLimiter
from tests.mock_acoustid import MockAcoustId, fixture


def test_windows() -> None:
    """60 s from 30 s into the slice; a shorter slice's middle half (15-60 s); none
    under 15 s; an estimated offset two windows, 15 s and 60 s in."""
    assert windows(100_000, 340_000) == [Window(130_000, 60_000)]
    assert windows(0, 90_000) == [Window(30_000, 60_000)]
    assert windows(0, 80_000) == [Window(20_000, 40_000)]
    assert windows(0, 20_000) == [Window(2_500, 15_000)]
    assert windows(0, 14_000) == []
    assert windows(1_000, 241_000, offset_is_estimate=True) == [
        Window(16_000, 60_000),
        Window(61_000, 60_000),
    ]
    # Too short for two: as if it were not an estimate.
    assert windows(0, 100_000, offset_is_estimate=True) == [Window(30_000, 60_000)]
    assert str(Window(2_599_000, 60_000)) == "43:19-44:19"


def test_fingerprint_cuts_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], list[str]]] = []

    def run(cut: list[str], calc: list[str]) -> str:
        calls.append((cut, calc))
        return json.dumps({"duration": 0.0, "fingerprint": "AQAA"})

    monkeypatch.setattr(fingerprint, "run_pipeline", run)
    path = Path("/episodes/show.opus")
    assert fingerprint.fingerprint(path, Window(130_000, 60_000)) == "AQAA"
    [(cut, calc)] = calls
    assert cut[cut.index("-ss") + 1 :][:2] == ["130.000", "-t"]
    assert cut[cut.index("-t") + 1] == "60.000"
    assert cut[cut.index("-i") + 1] == str(path)
    assert calc[0] == "fpcalc" and calc[calc.index("-length") + 1] == "60"
    assert calc[-1] == "-"  # reads the cut from the pipe

    monkeypatch.setattr(fingerprint, "run_pipeline", lambda cut, calc: "{}")
    with pytest.raises(fingerprint.FingerprintError):
        fingerprint.fingerprint(path, Window(0, 15_000))


def test_missing_tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def popen(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError(2, "No such file", "fpcalc")

    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(fingerprint.FingerprintToolMissing, match="fpcalc"):
        fingerprint.fingerprint(tmp_path / "a.opus", Window(0, 15_000))


@pytest.mark.network
def test_real_fpcalc(tmp_path: Path) -> None:
    """The real ``ffmpeg | fpcalc`` on generated audio (needs ``fpcalc``); with
    ``EP_ACOUSTID_API_KEY`` (and ``EP_ACOUSTID_USER_KEY``) set, also a real lookup of
    it (no match expected)."""
    path = tmp_path / "tone.flac"
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:duration=40"]
    noise = ["-f", "lavfi", "-i", "anoisesrc=d=40:a=0.1"]
    mix = ["-filter_complex", "amix=inputs=2", str(path)]
    subprocess.run(["ffmpeg", "-v", "error", *tone, *noise, *mix], check=True)
    print_ = fingerprint.fingerprint(path, Window(10_000, 20_000))
    assert print_.startswith("AQAA")
    if key := os.environ.get("EP_ACOUSTID_API_KEY"):
        with AcoustId(key, user_key=os.environ.get("EP_ACOUSTID_USER_KEY")) as client:
            assert isinstance(client.lookup([print_], 40), list)


def _client(mock: MockAcoustId, user_key: str | None = None) -> AcoustId:
    return AcoustId("key", user_key=user_key, transport=mock.transport, limiter=RateLimiter(0))


def test_lookup() -> None:
    mock = MockAcoustId({"FP": "lookup_area_green_light"})
    [first, second] = _client(mock, user_key="user").lookup(["FP"], 239)
    assert (first.score, second.score) == (0.93, 0.87)
    assert second.recordings[0].title == "Green Light"
    assert second.recordings[0].releasegroups[0].title == "Fragments of the Morning"
    [form] = mock.lookups
    assert form == {
        "client": "key",
        "user": "user",
        "meta": "recordings releasegroups compress",
        "maxdurationdiff": "30",
        "format": "json",
        "duration": "239",
        "fingerprint": "FP",
    }
    assert _client(mock).lookup(["other"], 239) == []


def test_batch_lookup() -> None:
    """Two windows in one request; each track once, with its best score."""
    mock = MockAcoustId({"FP1": "lookup_area_green_light"})
    results = _client(mock).lookup(["FP0", "FP1"], 239)
    assert [result.score for result in results] == [0.93, 0.87]
    [form] = mock.lookups
    assert form["batch"] == "1"
    assert (form["fingerprint.0"], form["fingerprint.1"]) == ("FP0", "FP1")
    assert form["duration.0"] == form["duration.1"] == "239"


def test_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transient failure is retried, then ``AcoustIdUnavailable``; an error AcoustID
    answers is ``AcoustIdError`` with its code (a real response)."""
    waits: list[float] = []
    monkeypatch.setattr(acoustid, "sleep", waits.append)
    mock = MockAcoustId()
    mock.status = 503
    with pytest.raises(AcoustIdUnavailable):
        _client(mock).lookup(["FP"], 239)
    assert len(mock.lookups) == 1 + acoustid.RETRIES and waits == [1.0, 2.0]

    mock = MockAcoustId()
    mock.status, mock.body = 400, fixture("error_invalid_key")
    with pytest.raises(AcoustIdError) as error:
        _client(mock).lookup(["FP"], 239)
    assert error.value.code == acoustid.INVALID_API_KEY
    assert not isinstance(error.value, AcoustIdUnavailable)
    assert len(mock.lookups) == 1
