"""NTS import: a radio episode, its audio and its tracklist.

Input: an NTS episode page URL (canonical, ``ep.metadata.nts.episode_ref``). The
importer

1. fetches the episode (with its tracklist) and its show from NTS's API
   (``ep.metadata.nts``). An episode that is not there is a ``metadata_not_found``
   issue, one that cannot be fetched a ``fetch_failed`` issue, a response in a shape
   EP does not know (the API is undocumented) an ``unexpected_response`` issue; all
   offer a retry. Show and episode images are fetched into the job's work directory;
2. describes one download: the episode audio, from its SoundCloud upload (or, without
   one, from the episode page, which yt-dlp follows to wherever NTS hosts it), with
   ``yt-dlp -x``. Sources: an ``nts`` link (the episode page) → the ``soundcloud`` link
   → the ``file``;
3. describes each tracklist entry (``ep.importers.radio_episodes``, which matches them,
   looks up their MusicBrainz albums and writes the radio rows): the station's artist
   and title, the ISRC, Deezer, ACRCloud and NTS ids (matched, and stored as external
   IDs), the MusicBrainz recording MBID, and the time range, a ``slice`` of the episode
   file: the detected ``offset``/``duration``, else NTS's estimate (flagged
   ``offset_is_estimate``); an entry without either has no slice. The detected
   duration (``IncomingTrack.min_length_ms``) is only roughly how long the entry
   played, never the recording's length: it runs about up to the next detected entry
   (talk and crossfades included), and plays are often cut short. The track key is
   the episode URL and the entry's NTS ``uid`` (else its position);
4. ``apply`` (``RadioImporter.apply``) writes the show (station ``nts``, the show alias)
   and the episode, and links the SoundCloud source the file came from to the episode
   page (``link_page``).

NTS genres and moods become tags of the episode when the import creates it.

Details: entries are optional loose tracks matched by MBID, ISRC/Deezer/ACRCloud/NTS
uid, then fuzzy artist + title. The audio goes to
``_radio/NTS/<Show>/<YYYY-MM-DD Episode>.<ext>``. From the Docker image (2026-11) the
NTS API and the SoundCloud download both work; a bot check would be a
``fetch_failed``/``download_failed`` issue with retry, never worked around.
"""

from sqlmodel import select

from ep.importers.framework import ImportFailed, JobContext
from ep.importers.proposal import (
    Choice,
    IncomingExternalId,
    IncomingImage,
    IncomingMedium,
    IncomingRadio,
    IncomingRadioEpisode,
    IncomingRadioShow,
    Issue,
    IssueKind,
    LogLevel,
    Origin,
    Proposal,
    Subject,
    SubjectType,
    issue_id,
)
from ep.importers.radio_episodes import RadioImporter, StationEntry
from ep.metadata.nts import (
    EpisodeRef,
    Nts,
    NtsEpisode,
    NtsNotFound,
    NtsShow,
    NtsTrack,
    NtsUnexpectedResponse,
    NtsUnreachable,
    episode_ref,
)
from ep.models import ImportKind, JobStage, RadioStation, Source, SourceKind


def _external_ids(entry: NtsTrack) -> list[IncomingExternalId]:
    ids = []
    if entry.deezer_track_id is not None:
        ids.append(IncomingExternalId(scheme="deezer", value=str(entry.deezer_track_id)))
    if entry.acr_id:
        ids.append(IncomingExternalId(scheme="acr", value=entry.acr_id))
    if entry.uid:
        ids.append(IncomingExternalId(scheme="nts", value=entry.uid))
    return ids


def time_ranges(tracklist: list[NtsTrack]) -> list[tuple[int | None, int | None]]:
    """(start, end) in ms of each entry within the episode: offset plus duration (detected,
    else estimated); without a duration, up to the next entry's start (or open-ended for
    the last one); (None, None) without an offset."""
    starts = [entry.start_ms for entry in tracklist]
    ranges: list[tuple[int | None, int | None]] = []
    for index, entry in enumerate(tracklist):
        start, duration = starts[index], entry.duration_ms
        if start is None:
            ranges.append((None, None))
            continue
        end = start + duration if duration else None
        if end is None:
            # The next entry to start (the tracklist may be out of order).
            later = [s for s in starts if s is not None and s > start]
            end = min(later) if later else None
        ranges.append((start, end))
    return ranges


def station_entries(tracklist: list[NtsTrack]) -> list[StationEntry]:
    return [
        StationEntry(
            artist=entry.artist,
            title=entry.title,
            uid=entry.uid,
            start_ms=start,
            end_ms=end,
            estimate=entry.estimate,
            isrcs=[entry.isrc_id] if entry.isrc_id else [],
            external_ids=_external_ids(entry),
            mbid=entry.musicbrainz_track_id,
            min_length_ms=entry.detected_duration_ms,
        )
        for entry, (start, end) in zip(tracklist, time_ranges(tracklist), strict=True)
    ]


class NtsImporter(RadioImporter):
    kind = ImportKind.nts
    station_name = "NTS"

    def build(self, ctx: JobContext) -> Proposal:
        ref = episode_ref(ctx.job.input)
        if ref is None:
            raise ImportFailed(f"not an NTS episode URL: {ctx.job.input}")
        proposal = Proposal()
        ctx.stage(JobStage.fetch)
        fetched = self._fetch(ctx, ref)
        if fetched is None:
            return proposal
        episode, show = fetched
        ctx.log(
            f"NTS: {show.name!r}, episode {episode.name!r} of "
            f"{episode.broadcast:%Y-%m-%d}, {len(episode.tracklist)} tracklist entries"
            if episode.broadcast
            else f"NTS: {show.name!r}, episode {episode.name!r}, "
            f"{len(episode.tracklist)} tracklist entries"
        )
        medium = self._medium(ctx, ref, episode)
        proposal.media.append(medium)
        proposal.radio = IncomingRadio(
            show=IncomingRadioShow(
                station=RadioStation.nts,
                slug=ref.show,
                name=show.name,
                description=show.description or "",
                image=IncomingImage(url=show.media.image_url) if show.media.image_url else None,
            ),
            episode=IncomingRadioEpisode(
                slug=ref.episode,
                name=episode.name,
                description=episode.description or "",
                broadcast_at=episode.broadcast,
                location=episode.location_long,
                url=ref.url,
                image=(
                    IncomingImage(url=episode.media.image_url) if episode.media.image_url else None
                ),
                genres=[genre.value for genre in episode.genres],
                moods=[mood.value for mood in episode.moods],
            ),
            medium_key=medium.key,
        )
        self.add_tracklist(ctx, proposal, station_entries(episode.tracklist))
        self.finish_build(ctx, proposal, medium)
        return proposal

    def _fetch(self, ctx: JobContext, ref: EpisodeRef) -> tuple[NtsEpisode, NtsShow] | None:
        subject = Subject(type=SubjectType.radio_episode, key=ref.url, label=ref.url)

        def issue(kind: IssueKind, message: str) -> None:
            ctx.raise_issue(
                Issue(
                    id=issue_id(kind, ref.url),
                    kind=kind,
                    message=message,
                    subject=subject,
                    choices=[Choice.retry],
                )
            )

        try:
            with Nts(transport=self.transport) as nts:
                return nts.get_episode(ref), nts.get_show(ref.show)
        except NtsNotFound as e:
            issue(IssueKind.metadata_not_found, f"The NTS episode is not there (any more): {e}")
        except NtsUnreachable as e:
            # The network, a server error, a bot check: the inbox offers a retry.
            issue(IssueKind.fetch_failed, f"The NTS episode could not be fetched: {e}")
        except NtsUnexpectedResponse as e:
            issue(
                IssueKind.unexpected_response,
                f"NTS's API answered in a shape EP does not know (it is undocumented and "
                f"may have changed): {e}",
            )
        return None

    def _medium(self, ctx: JobContext, ref: EpisodeRef, episode: NtsEpisode) -> IncomingMedium:
        if (url := episode.soundcloud_url) is not None:
            origin = Origin(kind=SourceKind.soundcloud, uri=url)
        else:
            sources = ", ".join(a.source for a in episode.audio_sources) or "none"
            ctx.log(
                f"no SoundCloud upload (audio sources: {sources}): downloading from the "
                "episode page",
                LogLevel.warning,
            )
            origin = Origin(kind=SourceKind.nts, uri=ref.url)
        return IncomingMedium(key=ref.url, path=None, managed=True, download=True, origin=origin)

    def link_page(self, ctx: JobContext, file: Source, page_url: str) -> None:
        """The source chain ``nts`` (episode page) → ``soundcloud`` → ``file``: the
        SoundCloud link the file came from gets the episode page as its parent."""
        link = file.parent
        if link is None or link.kind is not SourceKind.soundcloud or link.parent_id is not None:
            return
        page = ctx.session.exec(
            select(Source).where(Source.kind == SourceKind.nts, Source.uri == page_url)
        ).first()
        if page is None:
            page = Source(kind=SourceKind.nts, uri=page_url)
            ctx.session.add(page)
        link.parent = page  # the relationship: inserted before the update


__all__ = ["NtsImporter", "station_entries", "time_ranges"]
