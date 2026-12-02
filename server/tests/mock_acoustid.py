"""AcoustID's lookup (``ep.metadata.acoustid``) from saved responses in
``fixtures/acoustid``, and fake fingerprints (``ep.fingerprint.run_pipeline``).

- ``error_invalid_key``: a real response (2026-12-02) to a lookup with a key AcoustID
  does not know (HTTP 400, error code 4)
- ``lookup_area_green_light``: Area, "Green Light", in the documented shape of a
  ``meta=recordings releasegroups compress`` lookup (https://acoustid.org/webservice).
  Made by hand: the key at hand was refused (``error_invalid_key``), so no real lookup
  with results could be recorded. The AcoustID track IDs are real
  (``/v2/track/list_by_mbid`` of the two recordings, 2026-12-02), and so is everything
  about the recordings and their release groups (``tests.mock_musicbrainz``: the
  compilation recording, 225 s, on a Various Artists compilation, AcoustID score 0.93;
  the album recording, 226.6 s, on "Fragments of the Morning", 0.87)
- ``lookup_no_results``: no match, the documented shape, made by hand
"""

import json
import urllib.parse
from pathlib import Path

import httpx2

from ep.metadata.acoustid import API_URL

FIXTURES = Path(__file__).parent / "fixtures" / "acoustid"


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def fake_fpcalc(cut: list[str], calc: list[str]) -> str:
    """``ep.fingerprint.run_pipeline``'s output for a window: the fingerprint names the
    window's start and length ("FP@<start s>+<length s>")."""
    start, length = cut[cut.index("-ss") + 1], cut[cut.index("-t") + 1]
    return json.dumps({"duration": 0, "fingerprint": f"FP@{start}+{length}"})


class MockAcoustId:
    """Answers AcoustID lookups by fingerprint (``answers``: fingerprint -> fixture name;
    others: no results; ``status`` other than 200: every lookup fails with it) and
    passes other requests on to ``fallback`` (404 without one). ``lookups`` records the
    forms of the lookups."""

    def __init__(
        self,
        answers: dict[str, str] | None = None,
        fallback: httpx2.MockTransport | None = None,
    ) -> None:
        self.answers = answers or {}
        self.fallback = fallback
        self.status = 200
        self.body: bytes | None = None
        self.lookups: list[dict[str, str]] = []
        self.transport = httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if str(request.url) != API_URL:
            if self.fallback is None:
                return httpx2.Response(404, content=b"not found")
            return self.fallback.handle_request(request)
        form = dict(urllib.parse.parse_qsl(request.content.decode()))
        self.lookups.append(form)
        if self.status != 200:
            return httpx2.Response(self.status, content=self.body or b"")
        prints = [value for key, value in form.items() if key.startswith("fingerprint")]
        name = next((self.answers[p] for p in prints if p in self.answers), "lookup_no_results")
        if form.get("batch") == "1":
            body = json.loads(fixture(name))
            results = [
                {"index": index, "results": body["results"] if index == 0 else []}
                for index in range(len(prints))
            ]
            return httpx2.Response(200, json={"status": "ok", "fingerprints": results})
        return httpx2.Response(200, content=fixture(name))
