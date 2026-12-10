from fastapi import APIRouter

from ep.api import (
    artists,
    covers,
    details,
    health,
    imports,
    match_review,
    musicbrainz,
    notes,
    playlists,
    radio,
    recordings,
    relay,
    release_groups,
    repositories,
    search,
    server,
    share,
    sources,
    tags,
    tracks,
    urls,
)

router = APIRouter()
router.include_router(health.router)
router.include_router(server.router)
router.include_router(artists.router)
router.include_router(release_groups.router)
router.include_router(recordings.router)
router.include_router(tracks.router)
router.include_router(sources.router)
router.include_router(radio.router)
router.include_router(playlists.router)
router.include_router(recordings.radio_router)
router.include_router(artists.radio_router)
router.include_router(covers.router)
router.include_router(search.router)
router.include_router(notes.router)
router.include_router(details.router)
router.include_router(tags.router)
router.include_router(musicbrainz.router)
router.include_router(imports.router)
router.include_router(match_review.router)
router.include_router(urls.router)
router.include_router(repositories.router)
router.include_router(relay.router)
router.include_router(share.router)
router.include_router(share.links_router)
