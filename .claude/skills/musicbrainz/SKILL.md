---
name: musicbrainz
description: Read from or submit to MusicBrainz as the user (leon.handreke) — authenticated web service calls, or edits to MusicBrainz data such as fixing a release's tracklist or track lengths.
---

# MusicBrainz as the user

- Credentials: `ep/.envrc` (`MUSICBRAINZ_USERNAME`, `MUSICBRAINZ_PASSWORD` = digest auth
  token, not the account password). Local only; `source .envrc` (no direnv here).
- Authenticated call: `curl --digest -u "$MUSICBRAINZ_USERNAME:$MUSICBRAINZ_PASSWORD" -A "ep-client/0.1" "https://musicbrainz.org/ws/2/..."`
- API docs: https://musicbrainz.org/doc/MusicBrainz_API (writes:
  https://musicbrainz.org/doc/MusicBrainz_API#Submitting_data). The API can only submit
  tags, ratings, collections, barcodes and ISRCs.
- Everything else (tracklists, track lengths, titles, relationships) goes through the
  website's editors in the browser (Claude in Chrome, user logged in). Style guide:
  https://musicbrainz.org/doc/Style. Edits are public: write an edit note with the
  evidence, and let the user confirm before "Enter edit".
- Rate limit: 1 request per second.
