<p align="center">
  <img src="assets/AppIcon/icon_256x256@2x.png" width="250" alt="EP app icon: a record sliding out of its sleeve, a handwritten note card on top">
</p>

<h1 align="center">EP</h1>

A music library manager with Obsidian-style notes and links: a FastAPI/Postgres server
(`server/`) and a native macOS app (`app/`). Imports from folders, Bandcamp, YouTube, and
radio episodes from NTS and Mixcloud, matched against MusicBrainz; audio files are never
modified.

![Library with notes, tags and backlinks](docs/screenshots/libraryAlbum.png)

| | |
|---|---|
| ![Radio episode tracklist](docs/screenshots/radioEpisode.png) | ![Link autocomplete in a note](docs/screenshots/noteAutocomplete.png) |
| ![Search palette](docs/screenshots/searchResults.png) | ![Import queue](docs/screenshots/importQueue.png) |

## Run the server

Needs Docker. From `server/`:

```sh
docker compose up -d --build
docker compose run --rm api alembic upgrade head
curl localhost:8000/health
```

The API listens on `localhost:8000`. It mounts `~/Music/ep-Library` (managed library) and
`~/Music/Library` (watched, read-only). Details and settings: [`server/README.md`](server/README.md).

## Build and run the macOS app

Needs Xcode 26 (macOS 15 or later). From the repo root:

```sh
app/scripts/build.sh                        # Debug build
app/scripts/run.sh                          # run against localhost:8000
app/scripts/run.sh http://host:8000         # or another server
```

Or open `app/EP.xcodeproj` in Xcode and run the `EP` scheme. Details: [`app/README.md`](app/README.md).

## Install the macOS app with Homebrew

This repository is a Homebrew tap. Its formula ([`Formula/ep.rb`](Formula/ep.rb)) builds
EP.app from `main` on your Mac, so it needs Xcode 26 (macOS 15 or later). The build is
ad-hoc signed and never quarantined, so it opens without a Developer ID.

```sh
brew tap leonhandreke/ep https://github.com/leonhandreke/ep
brew trust leonhandreke/ep        # Homebrew loads formulae only from trusted taps
brew install --HEAD leonhandreke/ep/ep
ln -sfn "$(brew --prefix)/opt/ep/EP.app" /Applications/EP.app   # optional
```

Update to the latest `main` with `brew upgrade --fetch-HEAD leonhandreke/ep/ep`. The app
connects to `http://localhost:8000`; change the address in its Settings.
