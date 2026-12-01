"""A Subsonic API (1.16.1 with OpenSubsonic extensions) at ``/subsonic``, for players
such as Symfonium: clients take ``<server>/subsonic`` as the server URL and call
``/subsonic/rest/<method>.view``. It only reads EP's rows and changes playlists, through
the same code as the app's API (``ep.playback``, ``ep.radio``, ``ep.playlists``); it is not
in the OpenAPI document.

Mapping (``ep.subsonic.library``): two music folders, Library and Radio. A release group
is an album, its playable tracks its songs, an artist's loose recordings a "Loose tracks"
album; a radio show is an artist, an episode with audio an album with one song (the whole
episode). Notes are read-only text: an artist's as its biography, a release group's as
album notes, a recording's as its songs' ``comment``; a show's and an episode's after
the station's description. Ids name what they are (``ep.subsonic.protocol.Kind``):
``al-<release group id>``, ``tr-<track id>``, ``re-<episode id>``, ...

Streams (``ep.subsonic.stream``) send a whole file as it is; a time range of a file is
cut out without re-encoding. Stars, ratings, scrobbles and play queues are accepted and
not stored; genres, lyrics, podcasts and shares are empty.
"""

from ep.subsonic.router import router

__all__ = ["router"]
