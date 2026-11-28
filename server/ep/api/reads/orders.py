"""The orders of lists that several endpoints show."""

from sqlmodel import col

from ep.models import RadioEpisode, ReleaseGroup

# Oldest first; undated release groups last. Partial dates sort correctly as text.
release_group_order = (
    col(ReleaseGroup.date).asc().nulls_last(),
    col(ReleaseGroup.title),
    col(ReleaseGroup.id),
)

# Newest first; episodes without a broadcast time last.
episode_order = (
    col(RadioEpisode.broadcast_at).desc().nulls_last(),
    col(RadioEpisode.name),
    col(RadioEpisode.id),
)
