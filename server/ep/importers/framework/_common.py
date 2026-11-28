"""Helpers on the incoming proposal that matching, applying and the importers share:
credit and release/track labels, MusicBrainz artists as incoming artists.
"""

import uuid
from collections.abc import Iterable, Sequence

from ep.importers.musicbrainz import artist_type
from ep.importers.proposal import (
    IncomingArtist,
    IncomingCreditPart,
    IncomingRelease,
    IncomingTrack,
    Proposal,
)
from ep.metadata.musicbrainz import MBArtist, MBArtistCreditPart, MBRelease


def credit_name(parts: Sequence[IncomingCreditPart]) -> str:
    return "".join(part.credited_name + part.join_phrase for part in parts)


def _artist_names(proposal: Proposal, parts: Sequence[IncomingCreditPart]) -> list[str]:
    return [name for p in parts for name in (p.credited_name, proposal.artist(p.artist_key).name)]


def mb_artist_key(mbid: uuid.UUID) -> str:
    return f"mbid:{mbid}"


def mb_credit(proposal: Proposal, parts: Iterable[MBArtistCreditPart]) -> list[IncomingCreditPart]:
    """Incoming credit parts for a MusicBrainz artist credit, adding its artists to the
    proposal (key ``mbid:<MBID>``, matched like any incoming artist)."""
    credit = []
    for part in parts:
        _add_mb_artist(proposal, part.artist)
        credit.append(
            IncomingCreditPart(
                artist_key=mb_artist_key(part.artist.id),
                credited_name=part.name,
                join_phrase=part.joinphrase,
            )
        )
    return credit


def _add_mb_artist(proposal: Proposal, artist: MBArtist) -> None:
    key = mb_artist_key(artist.id)
    if not any(incoming.key == key for incoming in proposal.artists):
        proposal.artists.append(
            IncomingArtist(
                key=key,
                name=artist.name,
                sort_name=artist.sort_name,
                disambiguation=artist.disambiguation,
                type=artist_type(artist),
                mbid=artist.id,
            )
        )


def mb_release_artists(release: MBRelease) -> list[MBArtist]:
    """Every artist ``import_release`` may credit for a release: the release group's
    credit (else the release's) and each recording's (else its track's). A release
    credited otherwise than its release group (a reissue under another name) leaves its
    own credit out."""
    group_credit = release.release_group.artist_credit if release.release_group else []
    parts = [*(group_credit or release.artist_credit)]
    for medium in release.media:
        for track in medium.tracks:
            parts += track.recording.artist_credit or track.artist_credit
    return list({part.artist.id: part.artist for part in parts}.values())


def release_label(release: IncomingRelease) -> str:
    return f"{release.title} — {credit_name(release.credit)}"


def track_label(track: IncomingTrack) -> str:
    return f"{track.position}. {track.title} — {credit_name(track.credit)}"
