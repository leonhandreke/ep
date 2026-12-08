"""Which MusicBrainz recording a piece of music is, from what is known of it: its
artist and title text, ISRCs, maybe an MBID, how long it is, and its audio
(``RecordingQuery``). Radio tracklist entries (``ep.importers.radio_albums``) are looked
up with it; what album the recording found is on is ``ep.importers.albums``' concern.

``RecordingFinder.candidates`` gives the recordings it may be, in order, each group only
if the ones before led nowhere (the caller says: an album found):

1. the given MBID (the station's, or that of the library recording an earlier import
   matched), when its recording fits the text at the bar a fingerprint match must
   reach (``FINGERPRINT_FIT_SCORE``, the numbers and the length too;
   ``RecordingFinder.given_misfit``: one that does not is only a hint, the caller
   decides);
2. with ``Fingerprints``, a fingerprint of its audio (``RecordingQuery.audio``) looked
   up on AcoustID: the recordings of the tracks it matches with a score of at least
   ``MIN_FINGERPRINT_SCORE`` whose title and artist also fit the text, at the lower bar
   ``FINGERPRINT_FIT_SCORE`` (a misspelt title; the numbers and the length are checked
   as for searches), ranked as search hits are, by the release groups AcoustID gives
   (``_fingerprint_rank``: studio first). Recordings it matches that do not fit the
   text (another artist, a translated title) are not taken: they are noted
   (``Tally.fingerprint_misfits``);
3. its ISRCs (``/isrc``): the recordings with one whose title and artist fit the text
   (``AUTO_MATCH_SCORE``);
4. recording searches (``_queries``), each only if the ones before found no hit that
   fits (at most seven requests for a query nothing fits; each search is made once a
   job):

   a. title and artist, as given;
   b. the title without a featured artist ("Principal (feat. Janet Jackson)") and any
      one of the artists ("A, B" or "A & B", the featured ones, each also without a
      leading "The"): MusicBrainz credits "Mary Lattimore & Julianna Barwick" where
      NTS says "Julianna Barwick, Mary Lattimore", "Strawbs" for "The Strawbs";
   c. that title and the MusicBrainz artists that have one of the artist names as an
      alias or sort name (an artist search each, at most ``MAX_ARTIST_SEARCHES``):
      "Hiroshi Yoshimura" is credited as 吉村弘, which a recording search by artist
      name does not find;
   d. that title only, its hits accepted only if the artist fits on its own at least
      ``STRONG_ARTIST_SCORE``.

   A hit counts if MusicBrainz scores it at least ``MIN_SEARCH_SCORE`` and it fits
   (``_measure``) whichever search found it: the same numbers in the title, title and
   artist (the credit's names, its artists' names and their aliases) fit the full text
   (``AUTO_MATCH_SCORE``; "Projections (Colle Remix)" is not "Projections"), and not
   much longer than it played (``RecordingQuery.played_ms``: a radio play is only
   roughly timed, so a shorter recording is no reason to doubt it). All hits that fit
   (of ``SEARCH_LIMIT``) are ranked (``_rank``): recordings on a studio release first,
   by the releases the search gives with each hit (no extra requests: the live and
   bootleg recordings of a song often come first), then those not longer than it
   played, then the best fit, then the most listened to (ListenBrainz,
   ``ep.metadata.popularity``: of a song's recordings that fit alike, the one people
   know), then the oldest studio release; at most ``MAX_SEARCH_HITS`` are given.

A group also names the recording it identifies even without an album, when that is
sure: given by MBID, the only one of an ISRC that fits, the only one a fingerprint
matches that fits (and MusicBrainz knows: AcoustID may name a merged recording's old
MBID), or the only search hit that fits and is on an official release that is not live
or a DJ mix (``_identifies``: a song's live and DJ-mix recordings share its title), or
the only hit that is the exact text (title and artist fit 100, the same numbers,
``_exact``; e.g. Phil Angotti's "World's Apart", only on another artist's DJ mix).

The exact text is also taken whatever was played: a hit more than ``MAX_LENGTH_FACTOR``
times as long as it played is not taken (a remix, a continuous mix, a long version),
unless it is the only hit that is the exact text (of several, the only one credited
letter for letter, ``_literal``) and is not longer than ``MAX_EXACT_LENGTH_MS``
(``_only_exact``): the radio played a snippet ("Astro Turf", 1:09, played for 0:16), or
its times are off. Long-form pieces (Brian Eno's "Thursday Afternoon", 61 minutes,
played for 0:11) stay unmatched; the text guards stay (Two Lone Swordsmen's "Still My
World (Continuous mix)" is not "Still My World", a remix is not the original).

An MBID MusicBrainz has merged into another recording is the other's: its lookup gives
the current recording (``RecordingFinder.current_mbid``).

Each lookup counts its requests and the hits that did not fit, with why (``Tally``),
for the caller's detail of how it went. Recordings a person said it is not
(``Tally.exclude``) are never taken. Lookups are remembered for the job.
"""

import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from ep.importers.fingerprints import (
    AudioSlice,
    Fingerprints,
    as_mb_recording,
    as_mb_release_group,
)
from ep.importers.mb_releases import (
    NOT_THE_PLAY,
    artist_ids,
    is_compilation,
    is_compilation_group,
    is_own_compilation,
    is_studio,
    is_studio_group,
    mb_recording_label,
    minutes,
)
from ep.matching.match import AUTO_MATCH_SCORE, DURATION_TOLERANCE_MS, numbers, text_score
from ep.matching.normalize import normalize_artist, normalize_title
from ep.metadata.acoustid import AcoustIdReleaseGroup, AcoustIdResult
from ep.metadata.musicbrainz import (
    MBArtist,
    MBArtistCreditPart,
    MBRecording,
    MBRelease,
    MusicBrainz,
    MusicBrainzNotFound,
    lucene_query,
    render_artist_credit,
)
from ep.metadata.popularity import NO_POPULARITY, Popularity

# Recording search hits below this MusicBrainz score (0-100) are not considered.
MIN_SEARCH_SCORE = 90
# Hits of a recording search: all that fit are ranked (``_rank``).
SEARCH_LIMIT = 25
# Search hits (that fit) whose releases are looked at, best first (each is a request,
# and one more for the release picked).
MAX_SEARCH_HITS = 3
# A hit of a search by title only must fit the station's artist this well on its own.
STRONG_ARTIST_SCORE = 95.0
# Artists of an entry looked up by alias (an artist search each).
MAX_ARTIST_SEARCHES = 3
# A recording more than this many times as long as the entry played is not it, unless
# it is the only one that is the station's exact text (``_only_exact``) and not longer
# than ``MAX_EXACT_LENGTH_MS``.
MAX_LENGTH_FACTOR = 2
MAX_EXACT_LENGTH_MS = 20 * 60_000
# AcoustID results (fingerprint matches) below this score (0-1) are not considered.
MIN_FINGERPRINT_SCORE = 0.8
# A recording a fingerprint matches must fit the station's text at least this well
# (title and artist, as ``_fit`` scores them; text alone must reach ``AUTO_MATCH_SCORE``).
FINGERPRINT_FIT_SCORE = 60.0

# MusicBrainz's names for missing text (as the NTS importer fills them in): not searched.
_UNKNOWN = {"[unknown]", "[untitled]"}

# "A, B", "A & B", "A x B", "A feat. B": the artists of the text, each compared on its
# own too.
_ARTIST_SEPARATORS = re.compile(r",|&| x | feat\.? | ft\.? | with ", re.IGNORECASE)
# A featured artist in a title: "Principal (feat. Janet Jackson)", "Song ft. X".
_TITLE_FEATURED = re.compile(
    r"\s*[(\[]\s*(?:feat|ft|featuring)\b\.?\s*([^)\]]*)[)\]]"
    r"|\s+(?:feat|ft|featuring)\b\.?\s+([^(\[]*)",
    re.IGNORECASE,
)
# "The Strawbs": MusicBrainz knows them as "Strawbs".
_THE = re.compile(r"^the\s+", re.IGNORECASE)


@dataclass(frozen=True)
class RecordingQuery:
    """What is known of a recording to look up: its artist and title text (a station's
    tracklist entry, a video's title), its ISRCs, how long it played (``played_ms``:
    roughly, an upper bound; see ``_measure``), and its audio, to fingerprint.

    ``file``: it is a whole file of the recording (a video), ``length_ms`` long (None:
    unknown). A hit must then be as long, within ``DURATION_TOLERANCE_MS``, and only a
    hit of a known length can be sure (``RecordingFinder.candidates``); the exact text is
    not taken whatever its length (``_only_exact``: that is for radio snippets)."""

    artist: str
    title: str
    isrcs: Sequence[str] = ()
    played_ms: int | None = None
    audio: AudioSlice | None = None
    file: bool = False
    length_ms: int | None = None

    @property
    def searchable(self) -> bool:
        """Whether artist and title are known (not MusicBrainz's "[unknown]")."""
        return not {self.artist, self.title} & _UNKNOWN


class RecordingFinder:
    """MusicBrainz (and AcoustID) lookups of recordings, remembered for the job (see
    the module docstring). ``fingerprints``: AcoustID lookups of the queries' audio
    (None: off)."""

    def __init__(
        self,
        musicbrainz: MusicBrainz,
        fingerprints: Fingerprints | None = None,
        popularity: Popularity = NO_POPULARITY,
    ) -> None:
        self.musicbrainz = musicbrainz
        self.fingerprints = fingerprints
        self.popularity = popularity
        self.releases: dict[uuid.UUID, list[MBRelease]] = {}
        self.searches: dict[str, list[MBRecording]] = {}
        self.artist_searches: dict[str, list[MBArtist]] = {}
        self.recordings: dict[uuid.UUID, MBRecording] = {}
        self.isrcs: dict[str, list[MBRecording]] = {}

    def given_misfit(self, query: RecordingQuery, mbid: uuid.UUID) -> str | None:
        """The given MBID's recording, labelled with why it is not the entry, if it does
        not fit the station's text at the bar a fingerprint match must reach
        (``FINGERPRINT_FIT_SCORE``: the station may misspell a title, or name only some
        artists); None if it fits, if MusicBrainz does not know it (the lookup by MBID
        tells) or if the entry has no artist or title to compare."""
        if not query.searchable:
            return None
        try:
            given = self.full(mbid)
        except MusicBrainzNotFound:
            return None
        measured = _measure(query, given, query.played_ms, min_score=FINGERPRINT_FIT_SCORE)
        if measured.reason is None:
            return None
        return f"{mb_recording_label(given)} ({measured.reason})"

    def candidates(
        self,
        query: RecordingQuery,
        mbid: uuid.UUID | None,
        tally: Tally,
        max_hits: int = MAX_SEARCH_HITS,
    ) -> Iterator[tuple[str, list[MBRecording], MBRecording | None]]:
        """The MusicBrainz recordings the entry may be, surest first, in groups (lazily:
        each group is only looked up if the ones before have no album), each with how
        it was found and the recording it identifies even without an album, if any: the
        only one that fits, given by MBID or ISRC, or found by a search and on an
        official release that is not live or a DJ mix (other recordings of the same
        title often are; ``_sure_hit``). Hits that do not fit go to ``tally``;
        ``max_hits``: the search hits given at most (best first)."""
        if mbid is not None:
            known = MBRecording(id=mbid, title=query.title)
            yield "by MBID", [known], known
            return  # the recording is known: no guessing
        played_ms = query.played_ms
        if self.fingerprints is not None:
            yield from self._by_fingerprint(query, played_ms, tally, max_hits)
        for isrc in query.isrcs:
            tally.requests += 1
            hits = [
                hit
                for hit in self._by_isrc(isrc)
                if tally.fit(query, hit, played_ms, "by ISRC") is not None
            ]
            yield "by ISRC", hits, _only(hits)
        if not query.searchable:
            return
        for how, search, min_artist_score in self._queries(query, tally):
            tally.requests += 1
            how = f"search by {how}"
            found = self._search(search)
            scored = [
                (hit, score)
                for hit in found
                if (score := tally.fit(query, hit, played_ms, how, min_artist_score)) is not None
            ]
            if (
                not scored
                and not query.file
                and (exact := _only_exact(query, found, tally)) is not None
            ):
                # The station's exact text, one recording: whatever the entry played.
                tally.misfits.pop(exact.id, None)
                scored = [(exact, 100.0)]
            if scored:
                listeners = self.listeners(hit for hit, _ in scored)
                scored.sort(key=lambda pair: _rank(*pair, played_ms, listeners.get(pair[0].id, 0)))
                hits = [hit for hit, _ in scored]
                yield how, hits[:max_hits], _sure_hit(query, hits)
                return

    def _by_fingerprint(
        self, query: RecordingQuery, played_ms: int | None, tally: Tally, max_hits: int
    ) -> Iterator[tuple[str, list[MBRecording], MBRecording | None]]:
        """The recordings a fingerprint of the entry's slice matches on AcoustID (at
        least ``MIN_FINGERPRINT_SCORE``) that also fit the station's text, at the lower
        bar ``FINGERPRINT_FIT_SCORE``, ranked (``_fingerprint_rank``); those that do not
        fit go to ``tally.fingerprint_misfits``. The only one that fits, if MusicBrainz
        knows it (AcoustID may name a merged recording's old MBID), identifies the
        entry's recording."""
        assert self.fingerprints is not None
        found = self.fingerprints.lookup(query.audio)
        if found is None:
            return
        tally.fingerprint_how = found.how
        if found.problem is not None:
            tally.fingerprint_notes.append(found.problem)
            return
        tally.requests += 1
        matched: list[
            tuple[MBRecording, Sequence[AcoustIdReleaseGroup], float, AcoustIdResult]
        ] = []
        below = 0.0
        for result in found.results:
            if result.score < MIN_FINGERPRINT_SCORE:
                below = max(below, result.score)
                continue
            for recording in result.recordings:
                if recording.id in tally.exclude:
                    continue
                if (hit := as_mb_recording(recording)) is None:
                    tally.fingerprint_misfits.append(
                        f"{recording.id} (score {result.score:.2f}, no title or artist on AcoustID)"
                    )
                    continue
                measured = _measure(query, hit, played_ms, min_score=FINGERPRINT_FIT_SCORE)
                if measured.reason is not None:
                    tally.fingerprint_misfits.append(
                        f"{mb_recording_label(hit)} (score {result.score:.2f}, {measured.reason})"
                    )
                    continue
                score = measured.score
                matched.append((hit, recording.releasegroups, score, result))
        listeners = self.listeners(hit for hit, *_ in matched)
        ranked = [
            (
                _fingerprint_rank(hit, groups, score, result, played_ms, listeners.get(hit.id, 0)),
                hit,
                result.score,
            )
            for hit, groups, score, result in matched
        ]
        if not ranked:
            if not tally.fingerprint_misfits:
                tally.fingerprint_notes.append(
                    f"best score {below:.2f}" if below else "no match on AcoustID"
                )
            return
        ranked.sort(key=lambda item: item[0])
        hits: dict[uuid.UUID, tuple[MBRecording, float]] = {}
        for _, hit, score in ranked:  # each once, best first
            hits.setdefault(hit.id, (hit, score))
        only = _only([hit for hit, _ in hits.values()])
        if only is None and query.file:
            # A file's audio on several recordings (an album's, a compilation's): the
            # best, if it ranks above all others (``_fingerprint_rank``: a studio release
            # group before compilations, those before live and other artists').
            tiers = {hit.id: rank[0] for rank, hit, _ in reversed(ranked)}
            best, *others = hits
            only = hits[best][0] if all(tiers[best] < tiers[o] for o in others) else None
        sure = only if only is not None and self.releases_of(only.id) else None
        for hit, score in list(hits.values())[:max_hits]:
            yield f"{found.how}, score {score:.2f}", [hit], sure

    def _queries(self, query: RecordingQuery, tally: Tally) -> Iterator[tuple[str, str, float]]:
        """The recording searches for the entry, in order (lazily: the first one with
        hits that fit is the last), each with what it searches by and the artist score
        a hit must reach on its own (see the module docstring)."""
        title, artist = query.title, query.artist
        yield "title and artist", lucene_query(recording=title, artist=artist), 0.0
        core, featured = _split_featured(title)
        artists = list(dict.fromkeys([*_artists(artist), *featured]))
        names = list(dict.fromkeys(n for a in artists for n in (a, _THE.sub("", a)) if n))
        recording = lucene_query(recording=core)
        if (core, names) != (title, [artist]):
            terms = " OR ".join(lucene_query(artist=name) for name in names)
            yield "title and each artist", f"{recording} AND ({terms})", 0.0
        if ids := self._artists_by_alias(artists[:MAX_ARTIST_SEARCHES], tally):
            terms = " OR ".join(f"arid:{id}" for id in ids)
            yield "title and artist alias", f"{recording} AND ({terms})", 0.0
        yield "title only", recording, STRONG_ARTIST_SCORE

    def listeners(self, hits: Iterable[MBRecording]) -> dict[uuid.UUID, int]:
        """How many people listened to each recording (ListenBrainz; none: 0)."""
        return self.popularity.recording_listeners(hit.id for hit in hits) or {}

    def _search(self, query: str) -> list[MBRecording]:
        if query not in self.searches:
            self.searches[query] = self.musicbrainz.search_recordings(query, limit=SEARCH_LIMIT)
        return self.searches[query]

    def _artists_by_alias(self, names: Sequence[str], tally: Tally) -> list[uuid.UUID]:
        """The MusicBrainz artists that have one of these names only as an alias or sort
        name ("Hiroshi Yoshimura" for 吉村弘): an artist search finds them by it, a
        recording search by artist name does not."""
        found: list[uuid.UUID] = []
        for name in names:
            tally.requests += 1
            if name not in self.artist_searches:
                query = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
                self.artist_searches[name] = self.musicbrainz.search_artists(query, limit=10)
            ours = normalize_artist(name)
            for hit in self.artist_searches[name]:
                if normalize_artist(hit.name) == ours or hit.id in found:
                    continue  # found by name already
                others = [hit.sort_name, *(alias.name for alias in hit.aliases)]
                if any(text_score(ours, normalize_artist(o)) >= AUTO_MATCH_SCORE for o in others):
                    found.append(hit.id)
        return found

    def releases_of(self, mbid: uuid.UUID) -> list[MBRelease]:
        if mbid not in self.releases:
            self.releases[mbid] = self.musicbrainz.releases_of_recording(mbid)
        return self.releases[mbid]

    def _by_isrc(self, isrc: str) -> list[MBRecording]:
        if isrc not in self.isrcs:
            self.isrcs[isrc] = self.musicbrainz.recordings_by_isrc(isrc)
        return self.isrcs[isrc]

    def current_mbid(self, mbid: uuid.UUID) -> uuid.UUID:
        """The MBID of the recording now: another one if MusicBrainz merged this one
        into it (a lookup of the old MBID gives the recording it was merged into)."""
        return self.full(mbid).id

    def full(self, mbid: uuid.UUID) -> MBRecording:
        """The recording looked up (its credit, length and works), once a job."""
        if mbid not in self.recordings:
            self.recordings[mbid] = self.musicbrainz.get_recording(mbid)
        return self.recordings[mbid]


@dataclass
class Tally:
    """One lookup's requests (searches and lookups made or remembered) and the hits
    that did not fit, each with why (the first reason it was rejected). ``exclude``:
    recordings a person said the entry is not. ``other_length``: for a whole file
    (``RecordingQuery.file``), the hits that fit but for their length (another edit of
    the song, or the same one MusicBrainz times differently), for the caller to ask
    about."""

    exclude: set[uuid.UUID] = field(default_factory=set)
    requests: int = 0
    misfits: dict[uuid.UUID, str] = field(default_factory=dict)
    other_length: dict[uuid.UUID, MBRecording] = field(default_factory=dict)
    # The fingerprint lookup: how it was made, the recordings it matched that do not fit
    # the station's text (each labelled, with its score and why), and
    # what else came of it (no match, a failure).
    fingerprint_how: str = ""
    fingerprint_misfits: list[str] = field(default_factory=list)
    fingerprint_notes: list[str] = field(default_factory=list)

    def note(self) -> str:
        """The fingerprint lookup, for a detail that is not about it ("" if none)."""
        parts = [*self.fingerprint_misfits, *self.fingerprint_notes]
        if not parts:
            return ""
        what = "; ".join(self.fingerprint_misfits)
        if self.fingerprint_misfits:
            what = f"also matches {what}, which do not fit the station's text"
        what = "; ".join([what, *self.fingerprint_notes] if what else self.fingerprint_notes)
        return f" ({self.fingerprint_how or 'fingerprint'}: {what})"

    def nothing(self) -> str:
        """What the lookups that found nothing did."""
        if not self.misfits:
            return f"{self.requests} lookups, no hits"
        reasons = Counter(self.misfits.values())
        why = ", ".join(f"{reason} {count}" for reason, count in reasons.most_common())
        return f"{self.requests} lookups, {len(self.misfits)} recordings, none fits ({why})"

    def fit(
        self,
        query: RecordingQuery,
        hit: MBRecording,
        played_ms: int | None,
        how: str,
        min_artist_score: float = 0.0,
    ) -> float | None:
        """``_fit``, for a hit MusicBrainz scored at least ``MIN_SEARCH_SCORE`` (ISRC
        lookups give no score) and not excluded."""
        if hit.id in self.exclude:
            self.misfits.setdefault(hit.id, "dismissed")
            return None
        measured = _measure(query, hit, played_ms, min_artist_score)
        if hit.score is not None and hit.score < MIN_SEARCH_SCORE:
            self.misfits.setdefault(hit.id, "score")
            return None
        if measured.reason is not None:
            self.misfits.setdefault(hit.id, measured.reason)
            if (
                measured.reason == "duration"
                and query.file
                and _measure(replace(query, file=False), hit, played_ms, min_artist_score).reason
                is None
            ):
                self.other_length.setdefault(hit.id, hit)
            return None
        return measured.score


def _identifies(hit: MBRecording) -> bool:
    """Whether a search hit, the only one that fits, is the entry's recording even
    without an album: it is on an official release that is not live or a DJ mix (by
    the releases the search gives with it)."""
    return any(
        release.status == "Official"
        and release.release_group is not None
        and not NOT_THE_PLAY & set(release.release_group.secondary_types)
        for release in hit.releases
    )


def _exact(query: RecordingQuery, hit: MBRecording) -> bool:
    """Whether a recording's title and artist are the station's text exactly (each fits
    100, the same numbers), whatever its length."""
    measured = _measure(query, hit, None)
    return measured.reason is None and measured.title >= 100 and measured.artist >= 100


def _literal(query: RecordingQuery, hit: MBRecording) -> bool:
    """Whether a recording's title and artist credit are the station's text letter for
    letter (case and spacing aside)."""

    def text(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).replace("\u2019", "'")
        return " ".join(value.casefold().split())

    return text(hit.title) == text(query.title) and text(
        render_artist_credit(hit.artist_credit)
    ) == text(query.artist)


def _only_exact(
    query: RecordingQuery, hits: Sequence[MBRecording], tally: Tally
) -> MBRecording | None:
    """The hit that is the station's exact text (``_exact``), when it is the only one
    of the search's hits that is (of those MusicBrainz scores at least
    ``MIN_SEARCH_SCORE``; of several, the only one credited with the station's very text,
    ``_literal``: "The Tobacconists!" rather than "The Tobacconists"), is not excluded,
    was rejected only for being longer than the entry played, and is not longer than
    ``MAX_EXACT_LENGTH_MS`` (a long-form piece, a continuous mix): the radio played a
    snippet, or the station's times are off."""
    exact = {
        hit.id: hit
        for hit in hits
        if (hit.score is None or hit.score >= MIN_SEARCH_SCORE) and _exact(query, hit)
    }
    if len(exact) > 1:  # the one credited with the station's very text, if only one is
        literal = [hit for hit in exact.values() if _literal(query, hit)]
        exact = {hit.id: hit for hit in literal}
    if len(exact) != 1:  # (a rejected one counts: the other is not surely it)
        return None
    [hit] = exact.values()
    if (
        hit.id in tally.exclude
        or tally.misfits.get(hit.id) != "duration"
        or (hit.length or 0) > MAX_EXACT_LENGTH_MS
    ):
        return None
    return hit


def _sure_hit(query: RecordingQuery, hits: Sequence[MBRecording]) -> MBRecording | None:
    """The search hit (of those that fit, best first) that is surely the recording, even
    without an album: the only one, on an official release that is not live or a DJ mix
    (``_identifies``) or the exact text (``_exact``); for a file of a known length, the
    only one of a known length (as long as the file, or ``_measure`` would have rejected
    it)."""
    if query.file:
        if query.length_ms is None:
            return None
        return _only([hit for hit in hits if hit.length is not None])
    only = _only(hits)
    return only if only is not None and (_identifies(only) or _exact(query, only)) else None


def _only(hits: Sequence[MBRecording]) -> MBRecording | None:
    return hits[0] if len({hit.id for hit in hits}) == 1 else None


def _rank(hit: MBRecording, score: float, played_ms: int | None, listeners: int = 0) -> tuple:
    """The order in which fitting search hits are tried (smallest first): those on a
    studio release (by the releases the search gives with each hit), then those on a
    compilation of their artists, before the others (live, bootleg, DJ-mix recordings
    of the same title, those only on other artists' compilations); then those
    not longer than the entry played; then the better fit; then the most listened to
    (ListenBrainz, ``listeners``: a song's best-known recording); then the one on the
    oldest studio release (the original album rather than a later re-recording); then
    MusicBrainz's score."""
    studio = [release for release in hit.releases if is_studio(release)]
    artists = artist_ids(hit.artist_credit)
    # A search leaves out a release's credit when it is the recording's.
    own = any(
        is_own_compilation(release, artists)
        or (is_compilation(release) and not release.artist_credit)
        for release in hit.releases
    )
    longer = (
        hit.length is not None
        and played_ms is not None
        and hit.length > played_ms + DURATION_TOLERANCE_MS
    )
    dates = [release.date for release in studio if release.date]
    tier = 0 if studio else 1 if own else 2
    return (tier, longer, -score, -listeners, min(dates, default="~"), -(hit.score or 0))


def _fingerprint_rank(
    hit: MBRecording,
    groups: Sequence[AcoustIdReleaseGroup],
    score: float,
    result: AcoustIdResult,
    played_ms: int | None,
    listeners: int = 0,
) -> tuple:
    """The order in which recordings a fingerprint matches are tried, as ``_rank``
    orders search hits, by the release groups AcoustID gives with each (no release
    status): those on a studio release group, then on a compilation of their artists,
    before the others (live, DJ mixes, other artists' compilations: often a remaster's
    or a compilation's own recording of the same audio); then those not longer than the
    entry played; then the better fit; then the most listened to (ListenBrainz); then the
    better AcoustID score."""
    mb_groups = [as_mb_release_group(group) for group in groups]
    artists = artist_ids(hit.artist_credit)
    own = any(
        is_compilation_group(group) and not artist_ids(group.artist_credit).isdisjoint(artists)
        for group in mb_groups
    )
    tier = 0 if any(map(is_studio_group, mb_groups)) else 1 if own else 2
    longer = (
        hit.length is not None
        and played_ms is not None
        and hit.length > played_ms + DURATION_TOLERANCE_MS
    )
    return (tier, longer, -score, -listeners, -result.score)


def fits(query: RecordingQuery, hit: MBRecording, played_ms: int | None) -> bool:
    return _fit(query, hit, played_ms)[0] is not None


def _fit(
    query: RecordingQuery,
    hit: MBRecording,
    played_ms: int | None,
    min_artist_score: float = 0.0,
    min_score: float = AUTO_MATCH_SCORE,
) -> tuple[float, None] | tuple[None, str]:
    """How well a MusicBrainz recording fits the entry (``min_score``, by default
    ``AUTO_MATCH_SCORE``, to 100), or why it is not the entry (``_measure``)."""
    measured = _measure(query, hit, played_ms, min_artist_score, min_score)
    if measured.reason is not None:
        return None, measured.reason
    return measured.score, None


@dataclass(frozen=True)
class Measured:
    """How well a MusicBrainz recording's title and artist fit a radio entry's text
    (each 0-100, and ``score``, both together), and the first reason it is not the
    entry (None: it fits)."""

    title: float
    artist: float
    score: float
    reason: str | None


def _measure(
    query: RecordingQuery,
    hit: MBRecording,
    played_ms: int | None,
    min_artist_score: float = 0.0,
    min_score: float = AUTO_MATCH_SCORE,
) -> Measured:
    """How well a MusicBrainz recording fits the entry, and the first reason it is not
    the entry ("duration", "numbers", "title", "artist"; None: it fits): title and
    artist fit the station's text (``min_score``), the same numbers in the title, and
    not much longer than the entry played.

    ``played_ms`` (``IncomingTrack.min_length_ms``, NTS's detected duration) is only
    roughly how long the entry played: it runs about up to the next detected entry, so
    it includes talk and crossfades, and a play may be cut short. A recording shorter
    than it is therefore no reason to doubt a match; one more than ``MAX_LENGTH_FACTOR``
    times as long (plus ``DURATION_TOLERANCE_MS``) is not what was played (a continuous
    mix, a whole side). Entries with an estimated time have no ``played_ms``."""
    ours, theirs = normalize_title(query.title), normalize_title(hit.title)
    title_score = text_score(ours, theirs)
    artist_score = _artist_score(query.artist, hit.artist_credit)
    score = title_score * artist_score / 100
    reason: str | None = None
    if (
        hit.length is not None
        and played_ms is not None
        and hit.length > MAX_LENGTH_FACTOR * played_ms + DURATION_TOLERANCE_MS
    ) or (
        query.file
        and hit.length is not None
        and query.length_ms is not None
        and abs(hit.length - query.length_ms) > DURATION_TOLERANCE_MS
    ):
        reason = "duration"
    elif numbers(ours) != numbers(theirs):
        reason = "numbers"
    elif artist_score < min_artist_score:
        reason = "artist"
    elif score < min_score:
        reason = "title" if title_score < artist_score else "artist"
    return Measured(title_score, artist_score, score, reason)


def measure(artist_text: str, title_text: str, hit: MBRecording, played_ms: int | None) -> Measured:
    """``_measure`` for a station's text (a person's search, ``ep.match_review``)."""
    return _measure(RecordingQuery(artist_text, title_text), hit, played_ms)


def why(
    measured: Measured, hit: MBRecording, played_ms: int | None, min_artist_score: float = 0.0
) -> str:
    """Why a hit is not the entry (``measured.reason``), for people."""
    match measured.reason:
        case "duration":
            return f"{minutes(hit.length)} long, played about {minutes(played_ms)}"
        case "numbers":
            return "other numbers in the title"
        case "artist" if min_artist_score and measured.artist < min_artist_score:
            return (
                f"artist fits {measured.artist:.0f} (a search by title only needs "
                f"{min_artist_score:.0f})"
            )
        case "artist":
            return f"artist fits {measured.artist:.0f}"
        case "title":
            return f"title fits {measured.title:.0f}"
        case _:
            return f"fits {measured.score:.0f}"


def _artist_score(text: str, credit: list[MBArtistCreditPart]) -> float:
    """How well the station's artist text fits a credit: whole, or any one artist on
    either side (radio often names only some of them), by the name credited, the
    artist's name or one of its aliases (which recording searches give: "Hiroshi
    Yoshimura" for 吉村弘)."""
    queries = {normalize_artist(part) for part in [text, *_ARTIST_SEPARATORS.split(text)]}
    names = {render_artist_credit(credit)}
    for part in credit:
        names |= {part.name, part.artist.name, *(alias.name for alias in part.artist.aliases)}
    names = {normalize_artist(name) for name in names}
    return max(
        (text_score(query, name) for query in queries - {""} for name in names - {""}),
        default=0.0,
    )


def _artists(text: str) -> list[str]:
    """The artists named in the station's text ("A, B", "A & B", ...)."""
    return [part.strip() for part in _ARTIST_SEPARATORS.split(text) if part.strip()]


def _split_featured(title: str) -> tuple[str, list[str]]:
    """The title without a featured artist, and the featured artists:
    "Principal (feat. Janet Jackson)" -> ("Principal", ["Janet Jackson"])."""
    featured = [
        artist
        for match in _TITLE_FEATURED.finditer(title)
        for artist in _artists(match.group(1) or match.group(2) or "")
    ]
    core = " ".join(_TITLE_FEATURED.sub(" ", title).split())
    return (core, featured) if core else (title, [])
