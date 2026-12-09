"""Mixcloud API client: URLs, parsing the saved cloudcasts, time ranges, shape checks, the
live API."""

import json

import httpx2
import pytest

from ep.importers.download import is_downloadable
from ep.metadata import web
from ep.metadata.mixcloud import (
    API,
    ChapterSection,
    CloudcastRef,
    Mixcloud,
    MixcloudNotFound,
    MixcloudUnexpectedResponse,
    MixcloudUnreachable,
    TrackSection,
    cloudcast_ref,
    parse_cloudcast,
    time_ranges,
)
from ep.urls import LinkKind, classify
from tests.fakes import (
    MIXCLOUD,
    MIXCLOUD_NO_TRACKLIST,
    MIXCLOUD_TRACKLIST,
    mixcloud_transport,
)

TRACKLIST_FILE = MIXCLOUD / "cloudcast_jazzysport_radio-catalysts-wonderful-noise.json"
NO_TRACKLIST_FILE = MIXCLOUD / "cloudcast_leftooo_1116.json"
REF = CloudcastRef("jazzysport", "radio-catalysts-wonderful-noise-special-july-20-2012")


def test_cloudcast_urls() -> None:
    lefto = CloudcastRef(
        "leftooo",
        "1116-new-novelist-hidden-spheres-wonky-logic-jameszoo-dopplereffekt-skee-mask-ssslip",
    )
    for url in (
        "https://www.mixcloud.com/LeFtOoO/"
        "1116-new-novelist-hidden-spheres-wonky-logic-jameszoo-dopplereffekt-skee-mask-ssslip/",
        "https://mixcloud.com/leftooo/"
        "1116-new-novelist-hidden-spheres-wonky-logic-jameszoo-dopplereffekt-skee-mask-ssslip",
        " http://m.mixcloud.com/LeFtOoO/"
        "1116-new-novelist-hidden-spheres-wonky-logic-jameszoo-dopplereffekt-skee-mask-ssslip/"
        "?utm_source=x#comments ",
    ):
        assert cloudcast_ref(url) == lefto, url
    assert lefto.url == MIXCLOUD_NO_TRACKLIST
    # Slugs with letters beyond ASCII, pasted percent-encoded or not: decoded, as the
    # API wants them.
    flugel = CloudcastRef("leftooo", "1115-roman-flügel-al-wootton")
    for url in (
        "https://www.mixcloud.com/LeFtOoO/1115-roman-fl%C3%BCgel-al-wootton/",
        "https://www.mixcloud.com/LeFtOoO/1115-roman-fl%c3%bcgel-al-wootton/",
        "https://www.mixcloud.com/LeFtOoO/1115-roman-Flügel-al-wootton/",
    ):
        assert cloudcast_ref(url) == flugel, url
    for url in (
        "https://www.mixcloud.com/LeFtOoO/",
        "https://www.mixcloud.com/LeFtOoO/uploads/",
        "https://www.mixcloud.com/LeFtOoO/playlists/",
        "https://www.mixcloud.com/discover/jazz/",
        "https://www.mixcloud.com/live/LeFtOoO/",
        "https://www.mixcloud.com/a/b/c/",
        "https://www.mixcloud.example/a/b/",
        "ftp://www.mixcloud.com/a/b/",
        "not a url",
    ):
        assert cloudcast_ref(url) is None, url
    link = classify(MIXCLOUD_NO_TRACKLIST.replace("leftooo", "LeFtOoO"))
    assert link is not None and link.link_kind is LinkKind.mixcloud_cloudcast
    assert (link.import_kind, link.source_kind, link.url) == ("mixcloud", "mixcloud", lefto.url)
    assert is_downloadable(MIXCLOUD_TRACKLIST)
    assert not is_downloadable(MIXCLOUD_TRACKLIST.rstrip("/"))  # only canonical URLs


def test_parse_cloudcast() -> None:
    cloudcast = parse_cloudcast(TRACKLIST_FILE.read_bytes())
    assert cloudcast is not None
    assert cloudcast.name == "Radio Catalysts - Wonderful Noise Special  July 20 2012"
    assert cloudcast.owner.username == "jazzysport" and cloudcast.owner.display_name == "jazzysport"
    assert cloudcast.publish_date and cloudcast.publish_date.isoformat() == (
        "2012-08-07T07:09:12+00:00"
    )
    assert cloudcast.audio_length == 3562 and not cloudcast.is_exclusive
    assert cloudcast.tag_names == ["hip hop", "soul", "downtempo"]
    assert cloudcast.picture and cloudcast.picture.url == (
        "https://thumbnailer.mixcloud.com/unsafe/1024x1024/"
        "profile/c/8/a/d/d19f-cf9b-445c-846f-f71c1a8d8641"
    )
    assert [type(s) for s in cloudcast.sections].count(ChapterSection) == 5
    assert [(t.artist_name, t.song_name) for t in cloudcast.tracks] == [
        ("Quasimoto", "The Exclusive"),
        ("House Shoes", "Castles (The Sky Is Ours) (feat Jimetta Rose)"),
        ("Shafiq Husayn", "Electra (intro)"),
        ("Shafiq Husayn", "Nirvana"),
        ("Renaissance", "The Blues"),
        ("Julien Dyne", "Layer feat. Mara TK"),
    ]
    # A chapter (talk, a track not named) ends the track before it.
    assert time_ranges(cloudcast.sections) == [
        (0, 105_000),
        (294_000, 474_000),
        (1_038_000, 1_071_000),
        (1_071_000, 1_257_000),
        (1_437_000, 1_668_000),
        (2_280_000, 2_511_000),
    ]
    lefto = parse_cloudcast(NO_TRACKLIST_FILE.read_bytes())
    assert lefto is not None and lefto.sections == [] and lefto.tracks == []
    assert lefto.owner.display_name == "Lefto Early Bird"


def test_time_ranges() -> None:
    def track(start: float | None) -> TrackSection:
        return TrackSection.model_validate(
            {
                "__typename": "TrackSection",
                "artistName": "A",
                "songName": "T",
                "startSeconds": start,
            }
        )

    def chapter(start: float | None) -> ChapterSection:
        return ChapterSection.model_validate(
            {"__typename": "ChapterSection", "chapter": "UNKNOWN", "startSeconds": start}
        )

    # Untimed tracklists have no slices; the last track runs to the end; a chapter
    # ends the track before it; an out-of-order start ends at the next later one.
    assert time_ranges([track(None), track(None)]) == [(None, None), (None, None)]
    assert time_ranges([track(0), chapter(60), track(90.5), track(30)]) == [
        (0, 30_000),
        (90_500, None),
        (30_000, 60_000),
    ]
    assert time_ranges([chapter(0)]) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["data"]["cloudcastLookup"].pop("owner"), "owner"),
        (
            lambda d: d["data"]["cloudcastLookup"]["sections"].append({"__typename": "AdSection"}),
            "sections",
        ),
        (lambda d: d.update(errors=[{"message": "Cannot query field 'x'"}]), "Cannot query"),
        (lambda d: d.update(data=None), "without data"),
    ],
)
def test_shape_changes_fail_loudly(change, message: str) -> None:
    data = json.loads(TRACKLIST_FILE.read_bytes())
    change(data)
    with pytest.raises(MixcloudUnexpectedResponse, match=message):
        parse_cloudcast(json.dumps(data).encode())


def test_client_errors(web_sleeps: list[float]) -> None:
    requests: list[str] = []
    with Mixcloud(transport=mixcloud_transport(requests)) as mixcloud:
        assert mixcloud.get_cloudcast(REF).name.startswith("Radio Catalysts")
        with pytest.raises(MixcloudNotFound):
            mixcloud.get_cloudcast(CloudcastRef("jazzysport", "gone"))
    assert requests == [f"{API}#{REF.user}/{REF.slug}", f"{API}#jazzysport/gone"]
    asked = f"{API}#{REF.user}/{REF.slug}"
    blocked = {asked: httpx2.Response(403, content=b"<html>challenge</html>")}
    with (
        Mixcloud(transport=mixcloud_transport(responses=blocked)) as mixcloud,
        pytest.raises(MixcloudUnreachable),
    ):
        mixcloud.get_cloudcast(REF)
    down = {asked: httpx2.Response(503)}
    with (
        Mixcloud(transport=mixcloud_transport(responses=down)) as mixcloud,
        pytest.raises(MixcloudUnreachable, match="HTTP 503"),
    ):
        mixcloud.get_cloudcast(REF)
    assert web_sleeps == [web.RETRY_BACKOFF, 2 * web.RETRY_BACKOFF]  # POSTs retry too
    html = {asked: httpx2.Response(200, content=b"<html>maintenance</html>")}
    with (
        Mixcloud(transport=mixcloud_transport(responses=html)) as mixcloud,
        pytest.raises(MixcloudUnexpectedResponse, match="unexpected Mixcloud response"),
    ):
        mixcloud.get_cloudcast(REF)
    other = {asked: httpx2.Response(200, content=NO_TRACKLIST_FILE.read_bytes())}
    with (
        Mixcloud(transport=mixcloud_transport(responses=other)) as mixcloud,
        pytest.raises(MixcloudUnexpectedResponse, match="answered with LeFtOoO/"),
    ):
        mixcloud.get_cloudcast(REF)


def test_user_agent_is_generic() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=TRACKLIST_FILE.read_bytes())

    with Mixcloud(transport=httpx2.MockTransport(handle)) as mixcloud:
        mixcloud.get_cloudcast(REF)
    agent = seen[0].headers["user-agent"]
    assert agent.startswith("EP/") and "@" not in agent and "(" not in agent
    assert seen[0].method == "POST"
    assert json.loads(seen[0].content)["variables"] == {"username": REF.user, "slug": REF.slug}


@pytest.mark.network
def test_live_cloudcast() -> None:
    """Mixcloud's API still answers in the shape EP knows, for the fixture cloudcasts."""
    with Mixcloud() as mixcloud:
        cloudcast = mixcloud.get_cloudcast(REF)
        assert len(cloudcast.tracks) == 6 and len(cloudcast.sections) == 11
        lefto = cloudcast_ref(MIXCLOUD_NO_TRACKLIST)
        assert lefto is not None and mixcloud.get_cloudcast(lefto).sections == []
