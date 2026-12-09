"""Mixcloud import: a cloudcast (a show or mix someone uploaded) as a radio episode, its
audio and its tracklist, if it has one.

Input: a Mixcloud cloudcast page URL (canonical, lowercase:
``ep.metadata.mixcloud.cloudcast_ref``). The importer

1. fetches the cloudcast, with its owner and tracklist, from Mixcloud's GraphQL API
   (``ep.metadata.mixcloud``). A cloudcast that is not there (or private) is a
   ``metadata_not_found`` issue, one that cannot be fetched a ``fetch_failed`` issue,
   a response in a shape EP does not know an ``unexpected_response`` issue; all offer
   a retry. The owner's and the cloudcast's pictures are fetched into the job's work
   directory;
2. makes the owner (the account that uploaded it; Mixcloud has no shows) the radio
   show: station ``mixcloud``, the username (lowercase) as slug, the display name and
   biography, the owner's picture; and the cloudcast the episode: its slug, name,
   description, publish date as the broadcast time, its tags as genres, its picture;
3. describes one download: the cloudcast's audio, from its page, with ``yt-dlp -x``.
   Sources: a ``mixcloud`` link (the page) → the ``file``. An exclusive (Mixcloud
   Select) cloudcast is logged as such: yt-dlp cannot download it (a
   ``download_failed`` issue);
4. describes each track section as a tracklist entry (``ep.importers.radio_episodes``,
   which matches them, looks up their MusicBrainz albums and writes the radio rows):
   its artist and song name, and its time range, from its start up to the next
   section's (a chapter section, talk or a track the uploader did not name, ends it
   too; the last is open-ended), as a ``slice`` of the episode file. Times are the
   uploader's, not estimates; a section without one has no slice. Mixcloud gives no
   ids (no ISRC, no MBID): entries are matched by fuzzy artist + title. The track key
   is the cloudcast URL and the entry's position.

A cloudcast without a tracklist (many have none: ``sections`` empty) is the episode with
its audio and no entries. The audio goes to
``_radio/Mixcloud/<Owner>/<YYYY-MM-DD Name>.<ext>``.
"""

from ep.importers.framework import ImportFailed, JobContext
from ep.importers.proposal import (
    Choice,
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
from ep.metadata.mixcloud import (
    Cloudcast,
    CloudcastRef,
    Mixcloud,
    MixcloudNotFound,
    MixcloudUnexpectedResponse,
    MixcloudUnreachable,
    cloudcast_ref,
    time_ranges,
)
from ep.models import ImportKind, JobStage, RadioStation, SourceKind


def station_entries(cloudcast: Cloudcast) -> list[StationEntry]:
    return [
        StationEntry(
            artist=track.artist_name,
            title=track.song_name,
            uid=None,
            start_ms=start,
            end_ms=end,
        )
        for track, (start, end) in zip(
            cloudcast.tracks, time_ranges(cloudcast.sections), strict=True
        )
    ]


def _image(url: str | None) -> IncomingImage | None:
    return IncomingImage(url=url) if url else None


class MixcloudImporter(RadioImporter):
    kind = ImportKind.mixcloud
    station_name = "Mixcloud"

    def build(self, ctx: JobContext) -> Proposal:
        ref = cloudcast_ref(ctx.job.input)
        if ref is None:
            raise ImportFailed(f"not a Mixcloud cloudcast URL: {ctx.job.input}")
        proposal = Proposal()
        ctx.stage(JobStage.fetch)
        cloudcast = self._fetch(ctx, ref)
        if cloudcast is None:
            return proposal
        owner = cloudcast.owner
        tracks = len(cloudcast.tracks)
        ctx.log(
            f"Mixcloud: {owner.display_name!r} ({owner.username}), {cloudcast.name!r}"
            + (f" of {cloudcast.publish_date:%Y-%m-%d}" if cloudcast.publish_date else "")
            + (f", {tracks} tracklist entries" if tracks else ", no tracklist")
        )
        if cloudcast.is_exclusive:
            ctx.log(
                "exclusive to Mixcloud Select subscribers: yt-dlp cannot download it",
                LogLevel.warning,
            )
        medium = IncomingMedium(
            key=ref.url,
            path=None,
            managed=True,
            download=True,
            origin=Origin(kind=SourceKind.mixcloud, uri=ref.url),
        )
        proposal.media.append(medium)
        proposal.radio = IncomingRadio(
            show=IncomingRadioShow(
                station=RadioStation.mixcloud,
                slug=ref.user,
                name=owner.display_name.strip() or owner.username,
                description=owner.biog or "",
                image=_image(owner.picture.url if owner.picture else None),
            ),
            episode=IncomingRadioEpisode(
                slug=ref.slug,
                name=cloudcast.name,
                description=cloudcast.description or "",
                broadcast_at=cloudcast.publish_date,
                location=None,
                url=ref.url,
                image=_image(cloudcast.picture.url if cloudcast.picture else None),
                genres=cloudcast.tag_names,
                moods=[],
            ),
            medium_key=medium.key,
        )
        self.add_tracklist(ctx, proposal, station_entries(cloudcast))
        self.finish_build(ctx, proposal, medium)
        return proposal

    def _fetch(self, ctx: JobContext, ref: CloudcastRef) -> Cloudcast | None:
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
            with Mixcloud(transport=self.transport) as mixcloud:
                return mixcloud.get_cloudcast(ref)
        except MixcloudNotFound as e:
            issue(IssueKind.metadata_not_found, f"The Mixcloud upload is not there: {e}")
        except MixcloudUnreachable as e:
            issue(IssueKind.fetch_failed, f"The Mixcloud upload could not be fetched: {e}")
        except MixcloudUnexpectedResponse as e:
            issue(
                IssueKind.unexpected_response,
                f"Mixcloud's API answered in a shape EP does not know (it is undocumented "
                f"and may have changed): {e}",
            )
        return None


__all__ = ["MixcloudImporter", "station_entries"]
