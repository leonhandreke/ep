"""A MusicBrainz client that answers from saved responses in ``fixtures/musicbrainz``.

The fixtures are real responses, recorded once (minified):

- ``release_promises``: Floating Points, Pharoah Sanders & The London Symphony
  Orchestra, "Promises" (9 tracks, three-artist credit, ISRCs, genres: recorded again
  with ``inc=genres``, 2026-11-15)
- ``release_big_fun``: Miles Davis, "Big Fun" (2 CDs, a track title that differs from
  its recording title)
- ``release_promises_us_cd``: its US CD (``PROMISES_US_CD``, recorded 2026-12-07), the
  first edition of ``search_release_promises_tracks`` by date and by listeners
- ``url_promises``: the Bandcamp page of "Promises" with its release relations
- lookups of an artist, release group, recording and ISRC, a barcode search, and
  searches for artists ("bjork"), releases and recordings
- ``search_release_promises_tracks``: a release search by title, artist and track count
  (``release:"Promises" AND artist:"Floating Points" AND tracks:"9"``), answering every
  such search mentioning "promises" (but no "edition", like MusicBrainz, which keeps
  editions out of titles); ``search_release_empty`` (no hits) answers the others
- ``search_release_neighborhoods`` (``release:"Neighborhoods" AND artist:"Ernest
  Hood"``, answering release searches mentioning "neighborhoods") and
  ``release_neighborhoods``: Ernest Hood, "Neighborhoods" (8 tracks, digital release)
- ``url_rels_artist_floating_points``, ``url_rels_release_group_promises`` and
  ``url_rels_release_promises``: lookups with ``inc=url-rels`` (2026-11-18), answering
  every ``inc=url-rels`` lookup of these MBIDs (others: 404)
- ``artist_shinichi_atobe``: a lookup with ``inc=aliases`` (2026-11-19) of an artist
  named in Japanese ("跡部進一") with a primary English alias ("Shinichi Atobe")
- ``search_recording_empty``: a recording search without hits (``recording:"salt
  echoes" AND artist:"aedis"``), answering recording searches that do not mention
  "movement"
- ``search_recording_words_movement_1``: the free-text track search ("movement 1
  pharoah sanders", ``words_query``, limit 10, recorded 2026-12-07): a Kassa Overall
  cover on a mixtape, "Movement 1" on a DJ mix only, and two recordings "Promises:
  Movement 1", the second ``MOVEMENT_1`` (on 11 releases, ``PROMISES_RELEASE`` among
  them, and two compilations); ``listenbrainz_popularity_movement_1``: ListenBrainz's
  counts for them (``MockListenBrainz``)
- ``browse_releases_movement_1``: the releases of the recording "Movement 1"
  (``release?recording=``): "Promises" (``release_promises`` without tracks) and a
  made-up, older compilation; browsing another recording's releases is a 404

Radio tracklist entries (``ep.importers.radio_albums``; recorded 2026-12-02, searches
with ``limit=25``, browses with ``inc=release-groups+artist-credits``), each answering
exactly its query (``SEARCHES``), its recording (``BROWSE_RELEASES``) or its release:

- Area, "Green Light" (played 239 s): two recordings of 225 s and 226.6 s, the first
  only on a compilation (``browse_releases_area_green_light_compilation``), the
  second on the album "Fragments of the Morning" (``browse_releases_area_green_light``,
  ``release_fragments_of_the_morning``)
- Two Lone Swordsmen, "Still My World": only "Still My World (Continuous mix)", 2167 s
- Joni Mitchell, "All I Want": 15 hits, the first ones bootleg and live recordings
  (and one on "Blue" of unknown status), the recording on the album "Blue" the 9th
  (``browse_releases_all_i_want``, ``release_blue``)
- Julianna Barwick, Mary Lattimore, "Haze With No Haze": credited "Mary Lattimore &
  Julianna Barwick", found searching for each artist (``release_tragic_magic``)
- The Strawbs, "Benedictus": "Strawbs" on MusicBrainz, 14 recordings, the one on
  "Grave New World" (1972, ``release_grave_new_world``) the 12th
- Hiroshi Yoshimura, "Time Forest": credited 吉村弘, "Hiroshi Yoshimura" an alias (and
  the name of another artist), found by the artist's MBID
  (``search_artist_hiroshi_yoshimura``, ``release_soundscape_1_surround``)
- Cardi B, "Principal (feat. Janet Jackson)": "Principal" by "Cardi B feat. Janet
  Jackson" (``release_am_i_the_drama``)
- Maria Somerville, Colle, "Projections (Colle Remix)": the remix (on a remix EP
  only), and the original "Projections" (``search_recording_projections``)
- Popol Vuh, "Listen He Who Ventures": only on compilations, the oldest "Tantric
  Songs" (``release_tantric_songs``), credited to Popol Vuh; its lookup
  (``recording_listen_he_who_ventures``) for its credit
- Dolly Collins, "Missa Humana (excerpt)": only on a Various Artists compilation

Popol Vuh entries on other pressings of an album (``radio_albums``: one release per
release group, the same song, another edition; recorded 2026-12-02, release lookups
also with ``inc=recording-level-rels+work-rels``, recording lookups with
``inc=artist-credits+isrcs+work-rels``):

- "Hosianna Mantra" (release group ``HOSIANNA_MANTRA_GROUP``): the 2006 JP CD
  (``release_hosianna_mantra_jp``) and the 1981 US LP (``release_hosianna_mantra_us``),
  each with its own recordings ("Ah!" 286 s and 283 s, no works); the recordings
  "Hosianna - Mantra" (only on the JP CD) and the US "Ah!" (only on the US LP), each
  with its lookup and its releases
- "Die Nacht der Seele: Tantric Songs" (``NACHT_DER_SEELE_GROUP``): the 1979 original
  (``release_tantric_songs_1979``, 11 tracks) and the 2012 JP reissue
  (``release_tantric_songs_2012``), the same 11 recordings and 4 bonus tracks; "Wo
  bist du, der du überwunden hast?" of a digital release (``WO_BIST_DU``, its lookup
  and releases), linked to the work of the original's track 4 "Wo bist Du… / Gesegnet
  Du…" (``WO_BIST_DU_GESEGNET``); the bonus track "Im Garten der Ruhe (Piano Session
  Version)" (``IM_GARTEN_DER_RUHE``, only on the reissue)

A recording MusicBrainz merged into another (recorded 2026-12-03): Third Ear Band,
"Stone Circle", as NTS gives it (``STONE_CIRCLE_MERGED``): its lookup
(``recording_stone_circle_merged``) is the recording it was merged into
(``STONE_CIRCLE``), whose releases (``browse_releases_stone_circle``, recorded again
2026-12-07 with ``url-rels``: their Discogs links) have the album "Alchemy" (the 1969
LP ``release_alchemy``, and five reissues: the 1988 CD ``ALCHEMY_1988`` the most
listened to and collected together, ``MockListenBrainz``, ``MockDiscogs``); browsing the
old MBID's releases is a 404 here.

A release numbered otherwise than files tagged 1-21 on one disc (recorded 2026-12-03):
Heron, "Twice as Nice & Half the Price" (``TWICE_AS_NICE``, ``release_twice_as_nice``),
the 1971 UK 2x12" vinyl, media of 10 and 11 tracks; ``search_release_twice_as_nice_tracks``
(``release:"Twice As Nice & Half The Price" AND artist:"Heron" AND tracks:"21"``) answers
the folder importer's searches mentioning "twice as nice": this release and the 2004 JP
CD (whose lookup is a 404 here).

An MBID NTS gives that is not the entry's (recorded 2026-12-04): Caetano Veloso,
"Cucurrucucú Paloma" (played 220 s), given as ``CUCURRUCUCU_IGLESIAS``, a recording
credited to Alberto Iglesias (``recording_cucurrucucu_paloma_iglesias``) only on a
promo compilation (``browse_releases_cucurrucucu_paloma_iglesias``); the search
(``search_recording_cucurrucucu_paloma``) finds Caetano Veloso's ``CUCURRUCUCU`` on
the soundtrack "Hable con ella" (``browse_releases_cucurrucucu_paloma``,
``release_hable_con_ella``, 2002).
"""

import json
from pathlib import Path

import httpx2

from ep.metadata.discogs import Discogs
from ep.metadata.listenbrainz import ListenBrainz
from ep.metadata.musicbrainz import PATIENT, MusicBrainz, RateLimiter

FIXTURES = Path(__file__).parent / "fixtures" / "musicbrainz"

PROMISES_RELEASE = "f27dba9d-a46e-4f41-80ac-8e43d27e1152"
PROMISES_RELEASE_GROUP = "970f689d-1778-4953-b3ed-48d057625724"
# The US CD of "Promises" (the same recordings), the edition most listened to.
PROMISES_US_CD = "7469bd0f-e697-4234-88b8-61efc77c8062"
PROMISES_BANDCAMP = "https://floatingpoints.bandcamp.com/album/promises"
BIG_FUN_RELEASE = "a6549c4e-6b9a-4bfa-8786-15705082a136"
NEIGHBORHOODS_RELEASE = "811e5e0f-2d45-4917-b637-ee9108d7d561"
FLOATING_POINTS = "69d9c5ba-7bba-4cb7-ab32-8ccc48ad4f97"
SHINICHI_ATOBE = "5d456d0f-9d7f-4fd4-8a03-66b0d01d5b0f"
MOVEMENT_1 = "7a98380f-91e0-4ba4-8fcb-ded1dc0c8525"
MOVEMENT_1_ISRC = "USLB12010001"
# A recording of "Movement 1" in ``search_recording_movement`` only on a DJ mix.
MOVEMENT_1_DJ_MIX = "4ecdd69e-a8bb-4b01-b510-809a1c3abc71"
# Recordings of radio snippets that are the station's exact text (recorded 2026-12-02).
DORIS = "6812fb52-de70-4923-907c-0c204864ccf4"  # 3:39, "The Tobacconists!", an EP
DORIS_ALBUM = "4b9d209f-5008-4a9c-bf4b-9a7d25dddde3"  # 4:43, "The Tobacconists", an album
ALL_GONE = "af4d649a-13dc-4640-8884-18c4f6726646"  # 2:54, The Last of Us
FIND_ME = "eef59a02-cabb-4591-ac78-1873293bb6c1"  # 5:32, Cinematique 3
WORLDS_APART = "40c01754-818e-4811-9c96-2fe36d40f700"  # 2:45, only on a DJ mix
SCARLET = "8b44facc-735b-428b-8a82-1dea2020b12e"  # 2:58, an EP without status
ASTRO_TURF = "fbed7852-f0d0-48ce-afdb-12008258a9ac"  # 1:09, FJL
REST_HERE = "113b63a8-b4ca-44ce-b241-a31db3b3e883"  # 3:58, Rest Here
# Radio tracklist entries.
AREA_GREEN_LIGHT = "3b657f64-a07f-4dc6-b844-298e8891fe6e"
AREA_GREEN_LIGHT_COMPILATION = "1eb3fead-805f-4421-b0c0-7249a4525e1b"
FRAGMENTS_OF_THE_MORNING = "dfde6d66-1214-3727-90f9-354702111dab"
ALL_I_WANT = "f085a8df-24f6-4120-852a-5ad0d6ddb80d"
BLUE = "008a8b2e-3b20-3d77-999b-4f27378bf868"
HAZE_WITH_NO_HAZE = "5e669214-f9d0-450a-bb3b-2c06eb4aaae1"
TRAGIC_MAGIC = "5315e659-412e-4852-8911-815e9452823e"
BENEDICTUS = "c2d84bbd-63af-4155-8688-9113b7db344b"
GRAVE_NEW_WORLD = "14b21502-c038-4d58-9a6c-68234774ef90"
YOSHIMURA = "9a197894-1a40-4650-89a2-928dcfcd1ef6"
TIME_FOREST = "3517f092-5db5-4cb1-a65c-8467daabf04d"
SOUNDSCAPE_1_SURROUND = "5829c913-6891-4a6b-a912-2f0e307740ed"
PRINCIPAL = "002a00bb-5116-4172-97cc-34fce7729884"
AM_I_THE_DRAMA = "0c22d54d-7a8c-4ec5-baaa-4dd3f3b7ad1f"
PROJECTIONS_COLLE_REMIX = "c772698a-675f-4d44-a7a8-429afd2e100b"
LISTEN_HE_WHO_VENTURES = "8f86258f-1cbf-4d01-afff-ed459e825851"
TANTRIC_SONGS = "4e8656cc-7ba3-4c1e-9ab4-8f30527e8fd0"
MISSA_HUMANA = "536bdfd7-0c31-425f-8a10-7a968ce14e51"
# Popol Vuh on other pressings.
HOSIANNA_MANTRA_GROUP = "260933a0-3f74-38b8-8697-6f1c9265aa38"
HOSIANNA_MANTRA_JP = "94f40af7-ae93-4811-90fa-0eb11413107e"
HOSIANNA_MANTRA_US = "9202a276-dd34-4d22-8f3b-f49a99a92b2e"
HOSIANNA_MANTRA = "9215c19e-5d85-4c5a-bba2-84d4a375c35d"
AH_JP = "bc826826-506b-4ea8-8271-f743e7c01a80"
AH_US = "bcbd0243-6b19-40b7-85e5-db88f4ad6308"
NACHT_DER_SEELE_GROUP = "0bbd04f2-0663-4a56-8241-ebb01aa6a304"
TANTRIC_SONGS_1979 = "2a91539c-1e7c-48d6-b54d-c1edd08a8bf4"
TANTRIC_SONGS_2012 = "e037f469-cd49-447f-8d10-c645ecb63adf"
WO_BIST_DU = "75882bbf-4871-4e64-934a-872564117834"
WO_BIST_DU_GESEGNET = "aefc633c-382b-4ced-b135-8604cb3a015a"
IM_GARTEN_DER_RUHE = "9f9e0d77-5fc5-4479-8be8-491439672378"
# A recording merged into another.
STONE_CIRCLE_MERGED = "53d52b63-deb3-4d55-8f3c-ca90c912d109"
STONE_CIRCLE = "acc37334-62ab-44b3-9212-9e72aae8b986"
ALCHEMY = "1fa7d3f4-d5c6-41ca-8e92-77717ad3524e"
ALCHEMY_1988 = "987465d6-4537-4844-b93a-c7f36c1ed2c3"
# A release of two media for files numbered on one disc.
TWICE_AS_NICE = "c76143b5-e429-4fb4-99cb-2ba41e47909c"
# An MBID NTS gives that is not the entry's, and the entry's recording.
CUCURRUCUCU_IGLESIAS = "413af4db-55d4-431e-90d2-180d9a348288"
CUCURRUCUCU = "44bd23c5-21a8-49e5-b76b-bd3c6efd8c36"
HABLE_CON_ELLA = "13cd4b71-8868-4c3f-946c-6f70c79674fc"

LOOKUPS = {
    f"/ws/2/release/{PROMISES_RELEASE}": "release_promises",
    f"/ws/2/release/{PROMISES_US_CD}": "release_promises_us_cd",
    f"/ws/2/release/{BIG_FUN_RELEASE}": "release_big_fun",
    f"/ws/2/release/{NEIGHBORHOODS_RELEASE}": "release_neighborhoods",
    f"/ws/2/release/{FRAGMENTS_OF_THE_MORNING}": "release_fragments_of_the_morning",
    f"/ws/2/release/{BLUE}": "release_blue",
    f"/ws/2/release/{TRAGIC_MAGIC}": "release_tragic_magic",
    f"/ws/2/release/{GRAVE_NEW_WORLD}": "release_grave_new_world",
    f"/ws/2/release/{SOUNDSCAPE_1_SURROUND}": "release_soundscape_1_surround",
    f"/ws/2/release/{AM_I_THE_DRAMA}": "release_am_i_the_drama",
    f"/ws/2/release/{TANTRIC_SONGS}": "release_tantric_songs",
    f"/ws/2/recording/{LISTEN_HE_WHO_VENTURES}": "recording_listen_he_who_ventures",
    f"/ws/2/release/{HOSIANNA_MANTRA_JP}": "release_hosianna_mantra_jp",
    f"/ws/2/release/{HOSIANNA_MANTRA_US}": "release_hosianna_mantra_us",
    f"/ws/2/release/{TANTRIC_SONGS_1979}": "release_tantric_songs_1979",
    "/ws/2/release/a291678c-7adc-4248-b3af-8681a4eecada": "release_the_route",
    "/ws/2/release/2d6fb74b-e5e5-4e1f-96fa-f42b00392d28": "release_the_last_of_us",
    "/ws/2/release/858a289d-1b6a-4f02-871c-025450019c07": "release_cinematique_3",
    "/ws/2/release/66cd9700-10fd-46f2-9b46-320abfa64287": "release_fjl",
    "/ws/2/release/c6dbc60f-5475-4a92-ba75-b96804e8e235": "release_rest_here",
    f"/ws/2/release/{TANTRIC_SONGS_2012}": "release_tantric_songs_2012",
    f"/ws/2/recording/{HOSIANNA_MANTRA}": "recording_hosianna_mantra",
    f"/ws/2/recording/{AH_US}": "recording_ah_us",
    f"/ws/2/recording/{WO_BIST_DU}": "recording_wo_bist_du",
    f"/ws/2/recording/{IM_GARTEN_DER_RUHE}": "recording_im_garten_der_ruhe",
    f"/ws/2/recording/{STONE_CIRCLE_MERGED}": "recording_stone_circle_merged",
    f"/ws/2/release/{ALCHEMY}": "release_alchemy",
    f"/ws/2/release/{TWICE_AS_NICE}": "release_twice_as_nice",
    f"/ws/2/recording/{CUCURRUCUCU_IGLESIAS}": "recording_cucurrucucu_paloma_iglesias",
    f"/ws/2/release/{HABLE_CON_ELLA}": "release_hable_con_ella",
    f"/ws/2/artist/{FLOATING_POINTS}": "artist_floating_points",
    f"/ws/2/artist/{SHINICHI_ATOBE}": "artist_shinichi_atobe",
    f"/ws/2/release-group/{PROMISES_RELEASE_GROUP}": "release_group_promises",
    f"/ws/2/recording/{MOVEMENT_1}": "recording_movement_1",
    f"/ws/2/isrc/{MOVEMENT_1_ISRC}": "isrc_movement_1",
    "/ws/2/artist": "search_artist_bjork",
}

# Releases by recording (``release?recording=``).
BROWSE_RELEASES = {
    MOVEMENT_1: "browse_releases_movement_1",
    AREA_GREEN_LIGHT: "browse_releases_area_green_light",
    AREA_GREEN_LIGHT_COMPILATION: "browse_releases_area_green_light_compilation",
    ALL_I_WANT: "browse_releases_all_i_want",
    HAZE_WITH_NO_HAZE: "browse_releases_haze_with_no_haze",
    BENEDICTUS: "browse_releases_benedictus",
    TIME_FOREST: "browse_releases_time_forest",
    PRINCIPAL: "browse_releases_principal",
    PROJECTIONS_COLLE_REMIX: "browse_releases_projections_colle_remix",
    LISTEN_HE_WHO_VENTURES: "browse_releases_listen_he_who_ventures",
    MISSA_HUMANA: "browse_releases_missa_humana",
    HOSIANNA_MANTRA: "browse_releases_hosianna_mantra",
    AH_US: "browse_releases_ah_us",
    WO_BIST_DU: "browse_releases_wo_bist_du",
    IM_GARTEN_DER_RUHE: "browse_releases_im_garten_der_ruhe",
    DORIS: "browse_releases_doris",
    DORIS_ALBUM: "browse_releases_doris_album",
    ALL_GONE: "browse_releases_all_gone",
    FIND_ME: "browse_releases_find_me",
    WORLDS_APART: "browse_releases_worlds_apart",
    SCARLET: "browse_releases_scarlet",
    ASTRO_TURF: "browse_releases_astro_turf",
    REST_HERE: "browse_releases_rest_here",
    STONE_CIRCLE: "browse_releases_stone_circle",
    CUCURRUCUCU_IGLESIAS: "browse_releases_cucurrucucu_paloma_iglesias",
    CUCURRUCUCU: "browse_releases_cucurrucucu_paloma",
}

# Searches answered by their exact query: (path, query) -> fixture.
SEARCHES = {
    ("/ws/2/recording", query): name
    for query, name in {
        'recording:"Green Light" AND artist:"Area"': "search_recording_area_green_light",
        'recording:"Still My World" AND artist:"Two Lone Swordsmen"': (
            "search_recording_still_my_world"
        ),
        'recording:"Still My World"': "search_recording_still_my_world_title",
        'recording:"All I Want" AND artist:"Joni Mitchell"': "search_recording_all_i_want",
        'recording:"Haze With No Haze" AND (artist:"Julianna Barwick" OR '
        'artist:"Mary Lattimore")': "search_recording_haze_with_no_haze",
        'recording:"Benedictus" AND (artist:"The Strawbs" OR artist:"Strawbs")': (
            "search_recording_benedictus"
        ),
        f'recording:"Time Forest" AND (arid:{YOSHIMURA})': "search_recording_time_forest",
        'recording:"Principal" AND (artist:"Cardi B" OR artist:"Janet Jackson")': (
            "search_recording_principal"
        ),
        'recording:"Projections (Colle Remix)" AND (artist:"Maria Somerville" OR '
        'artist:"Colle")': "search_recording_projections_colle_remix",
        'recording:"Projections" AND artist:"Maria Somerville"': "search_recording_projections",
        'recording:"Listen He Who Ventures" AND artist:"Popol Vuh"': (
            "search_recording_listen_he_who_ventures"
        ),
        'recording:"Missa Humana (excerpt)" AND artist:"Dolly Collins"': (
            "search_recording_missa_humana"
        ),
        # Snippets the radio played of recordings that are the station's exact text
        # (recorded 2026-12-02).
        'recording:"Doris" AND artist:"The Tobacconists!"': "search_recording_doris",
        'recording:"All Gone (No Escape)" AND artist:"Gustavo Santaolalla"': (
            "search_recording_all_gone"
        ),
        'recording:"Find Me" AND artist:"Paul Haig"': "search_recording_find_me",
        'recording:"Thursday Afternoon" AND artist:"Brian Eno"': (
            "search_recording_thursday_afternoon"
        ),
        'recording:"World\'s Apart" AND artist:"Phil Angotti"': "search_recording_worlds_apart",
        # (as the NTS episode has it, the search answers alike)
        'recording:"World\u2019s Apart" AND artist:"Phil Angotti"': (
            "search_recording_worlds_apart"
        ),
        'recording:"Scarlet" AND artist:"Gyeongsu & June"': "search_recording_scarlet",
        'recording:"Astro Turf" AND artist:"Felicity J Lord"': "search_recording_astro_turf",
        'recording:"Rest Here" AND artist:"Car Culture"': "search_recording_rest_here",
        'recording:"Cucurrucucú Paloma" AND artist:"Caetano Veloso"': (
            "search_recording_cucurrucucu_paloma"
        ),
    }.items()
} | {
    (
        "/ws/2/recording",
        " AND ".join(
            f'(recording:"{word}" OR artist:"{word}" OR release:"{word}")'
            for word in ("movement", "1", "pharoah", "sanders")
        ),
    ): "search_recording_words_movement_1",
    ("/ws/2/artist", '"Hiroshi Yoshimura"'): "search_artist_hiroshi_yoshimura",
    ("/ws/2/artist", '"Two Lone Swordsmen"'): "search_artist_two_lone_swordsmen",
}

NOT_FOUND = {
    "error": "Not Found",
    "help": "For usage, please see: https://musicbrainz.org/development/mmd",
}


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def atobe_promises() -> bytes:
    """``release_promises`` with Shinichi Atobe, by his MusicBrainz name "跡部進一" (as
    in a release's credits: no aliases), in place of Floating Points."""
    text = fixture("release_promises").decode()
    for old, new in (
        (FLOATING_POINTS, SHINICHI_ATOBE),
        ('"name":"Floating Points"', '"name":"跡部進一"'),
        ('"sort-name":"Floating Points"', '"sort-name":"Atobe, Shinichi"'),
    ):
        text = text.replace(old, new)
    return text.encode()


URL_RELS = {
    f"/ws/2/artist/{FLOATING_POINTS}": "url_rels_artist_floating_points",
    f"/ws/2/release-group/{PROMISES_RELEASE_GROUP}": "url_rels_release_group_promises",
    f"/ws/2/release/{PROMISES_RELEASE}": "url_rels_release_promises",
}


def fixture_name(request: httpx2.Request) -> str | None:
    path, params = request.url.path, request.url.params
    if params.get("inc") == "url-rels":
        return URL_RELS.get(path)
    if (name := SEARCHES.get((path, params.get("query", "")))) is not None:
        return name
    if path == "/ws/2/url":
        return "url_promises" if params.get("resource") == PROMISES_BANDCAMP else None
    if path == "/ws/2/recording":
        query = params["query"].lower()
        return "search_recording_movement" if "movement" in query else "search_recording_empty"
    if path == "/ws/2/release" and "recording" in params:
        return BROWSE_RELEASES.get(params["recording"])
    if path == "/ws/2/release":
        query = params["query"]
        if "neighborhoods" in query.lower():
            return "search_release_neighborhoods"
        if "barcode:" in query:
            return "barcode_promises"
        if "tracks:" in query and "twice as nice" in query.lower():
            return "search_release_twice_as_nice_tracks"
        if "tracks:" in query:  # the folder importer's search
            return (
                "search_release_promises_tracks"
                if "promises" in query.lower() and "edition" not in query.lower()
                else ("search_release_empty")
            )
        return "search_release_promises"
    return LOOKUPS.get(path)


class NoWaitLimiter(RateLimiter):
    """A limiter that never sleeps: ``pauses`` records the pauses asked for (retry
    waits, Retry-After)."""

    def __init__(self) -> None:
        super().__init__(0)
        self.pauses: list[float] = []

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)


class MockMusicBrainz(MusicBrainz):
    """Serves the fixtures, and the Cover Art Archive images in ``covers`` (by URL; 404
    for others); ``requests`` records what was asked. Retries as an import job's client
    does (``PATIENT``), without sleeping (``limiter.pauses``)."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.covers: dict[str, bytes] = {}
        self.limiter = NoWaitLimiter()
        super().__init__(
            transport=httpx2.MockTransport(self._handle), limiter=self.limiter, retry=PATIENT
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if (cover := self.covers.get(str(request.url))) is not None:
            return httpx2.Response(200, content=cover)
        if (name := fixture_name(request)) is None:
            return httpx2.Response(404, content=json.dumps(NOT_FOUND))
        return httpx2.Response(200, content=fixture(name))


class MockListenBrainz(ListenBrainz):
    """Answers ``POST /1/popularity/recording`` from ``listenbrainz_popularity_movement_1``
    (real counts, recorded 2026-12-07, for the recordings of
    ``search_recording_words_movement_1``) and ``POST /1/popularity/release`` from
    ``listenbrainz_release_popularity`` (recorded 2026-12-07: the releases of
    ``search_release_promises_tracks``, the US CD most listened to, and of
    ``browse_releases_stone_circle``, the 1988 CD of "Alchemy"): each one asked for
    that it has, the others as nobody's. With ``down``, a 503. ``requests`` records
    what was asked."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.down = False
        super().__init__(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.down:
            return httpx2.Response(503, text="Service Temporarily Unavailable")
        entity = request.url.path.rsplit("/", 1)[-1]
        name = (
            "listenbrainz_popularity_movement_1"
            if entity == "recording"
            else "listenbrainz_release_popularity"
        )
        key = f"{entity}_mbid"
        known = {entry[key]: entry for entry in json.loads(fixture(name))}
        asked = json.loads(request.content)[f"{entity}_mbids"]
        empty = {"total_listen_count": None, "total_user_count": None}
        return httpx2.Response(200, json=[known.get(mbid, {key: mbid, **empty}) for mbid in asked])


DISCOGS_FIXTURES = Path(__file__).parent / "fixtures" / "discogs"


class MockDiscogs(Discogs):
    """Answers from ``fixtures/discogs`` (recorded 2026-12-07): the release
    ``release_1064217`` (Third Ear Band's "Alchemy", the 1969 UK LP, of master 86155)
    and ``master_86155_versions`` (its 30 versions with their collection counts); others
    are a 404. With ``down``, a 503. ``requests`` records what was asked. Never waits."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.down = False
        super().__init__(
            "test-token", transport=httpx2.MockTransport(self._handle), limiter=NoWaitLimiter()
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.down:
            return httpx2.Response(503, text="Service Unavailable")
        _, kind, id, *rest = request.url.path.split("/")
        name = f"{kind.rstrip('s')}_{id}" + ("_versions" if rest == ["versions"] else "")
        path = DISCOGS_FIXTURES / f"{name}.json"
        if not path.exists():
            return httpx2.Response(404, json={"message": "Release not found."})
        return httpx2.Response(200, content=path.read_bytes())
