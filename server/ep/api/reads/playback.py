"""How things play, as responses (``ep.playback`` results to ``PlaybackRead`` and
``PlayabilityRead``)."""

from ep.api.schemas import LinkRead, PlayabilityRead, PlaybackRead, RadioEpisodeTrackRefRead
from ep.playback import Playability, Playback


def playback_read(playback: Playback | None) -> PlaybackRead | None:
    return PlaybackRead.model_validate(playback) if playback is not None else None


def playability_read(playability: Playability) -> PlayabilityRead:
    link = playability.link
    radio = playability.radio
    return PlayabilityRead(
        state=playability.state,
        playback=playback_read(playability.playback),
        episode_track=(
            RadioEpisodeTrackRefRead(
                episode_track_id=radio.episode_track_id, episode_id=radio.episode_id
            )
            if radio is not None
            else None
        ),
        link=(
            LinkRead(source_id=link.id, kind=link.kind, url=link.uri or "")
            if link is not None
            else None
        ),
        missing_file_source_id=playability.missing_file_source_id,
    )
