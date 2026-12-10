# EP — macOS app

SwiftUI client for the EP server (`../server`). The plan and design it was built from are
archived in [`../docs/history/`](../docs/history/) (`frontend.md`, `frontend-design.md`); this
README and the code are the current reference.

Xcode 26.3, Swift 6.2, macOS 26.2 SDK, deployment target macOS 15. Swift 6 language
mode, strict concurrency, main-actor isolation by default and approachable concurrency
in the app and unit-test targets.

## Layout

```
EP.xcodeproj          hand-written; buildable folders, so new files need no project edits
EP/                   the app target
  App/                EPApp (scenes, menu commands, focused values)
  Connection/         ServerConnection (app-wide API client + connected/unreachable, retries
                      by itself while unreachable: 5, 10, 20, then 30 s), the banner,
                      RelayClient (lends this Mac's connection to the server's relay for
                      Bandcamp and YouTube while the app runs; Settings shows it),
                      ConnectionStatusText; LoadPhase (a store's load state), SheetPhase
                      (a sheet's) and ServerConnection.load (cancel the load before, run,
                      drop stale failures, report); allPages (every page of a paged list)
  Design/             Tokens.swift (all colours, fonts, sizes), ColumnGrid layout, RowAlignment,
                      Format (display formatting several features share)
    Components/       what several features share: ColumnHeader, ColumnMessage, DelayedSkeleton,
                      ColumnList (ColumnContent: skeleton / failure / empty text / list by load
                      phase; columnList, columnRow: a list column's List and row setup),
                      RowForeground, ListSelection (shownSelection, softSelection), HoverRowStyle,
                      SmallBorderedButtonStyle, FlowLayout, HairlineDivider, FloatingPopup
                      (suggestion lists over the window)
  Model/              value types every feature passes around: EntityRef (an entity's type and
                      ID), OpenTarget (what a link opens; WindowTarget, what a new window opens
                      to), RepositoryURI (an ep:// URI as its repository and decoded path)
  Settings/           AppSettings (UserDefaults + launch overrides), Settings window,
                      Repositories (/api/repositories: the server's, read-only, with Scan)
  Shell/              main window: WindowModel (per window: its stores, sheet, prompt, search
                      and actions), DetailPanelsModel (the four EntityDetails, cross-reloads),
                      MainWindow (layout only), toolbar, list columns, detail panels;
                      WindowSheet (the sheet a window presents), Navigation (NavigationHistory
                      and its location types), WindowNavigation (the window's history)
  Library/            artists / albums / tracks columns (LibraryColumns): ArtistList and
                      LibraryBrowser (per window: selection, history, navigate(to:)),
                      LibraryLocation, CoverImages, EmptyLibraryView (first launch)
  Sources/            a track's sources: SourcesStore, the tracks column's popover, the track
                      panel's Sources section
  Details/            detail panels: EntityDetails (one entity's note, tags, backlinks, radio
                      appearances from GET /api/entity-details), the Note / Tags / Linked from
                      sections (stacked in the Library's and the Radio view's panels; Links: ServiceLinks), tag suggestions,
                      EntitySummary (an entity as a mixed-type row shows it)
  NoteEditor/         the note editor: NoteLinks, NoteStyling, LinkQuery (pure, UTF-16
                      NSRange), NoteDocument (autosave, 409), LinkAutocomplete, NoteTextView
                      (TextKit 2) and its SwiftUI wrapper
  Radio/              RadioBrowser (per window: shows, episodes, tracklist, history,
                      navigate(to:), re-pointing entries), the three columns, the two
                      detail panels, the re-point sheet
  Playlists/          PlaylistStore (one for the app: the playlists, their items, every change),
                      PlaylistBrowser (per window: the playlist shown), the two columns, the
                      "Add to Playlist" menu, the name prompt, the track panel's Playlists section,
                      and the items column's "Add…": PlaylistTrackSearch and PlaylistAddSheet
                      (tracks from MusicBrainz, each with its album as metadata only);
                      TrackDrag: a track dragged onto a playlist row (from a playlist's items,
                      the tracks column, a radio tracklist or the player bar's cover; from any
                      window), carried as JSON on the drag pasteboard
  Search/             SearchStore (debounced, grouped, tag filter) and the ⌘K palette
  Editing/            edit forms (PATCH bodies) and their stores, the edit sheets, credits
                      as tokens, create by hand (Creator), MusicBrainz search
  Import/             ImportStore (one for the app: summary polling while jobs run, jobs,
                      logs, actions, toast, library reloads), ImportDraft (link kind via
                      /api/links/classify), ReviewModel (issues as
                      questions, defaults, keys, answers); the import and review sheets,
                      toolbar button, toast, PasteLinkMonitor (⌘V); MusicBrainzAlbumSheet
                      (an album from MusicBrainz as metadata only); MatchReviewModel and
                      MatchReviewSheet (radio entries' MusicBrainz candidates: accept,
                      none of these, search; GET/POST /api/match-review)
  Player/             Player (one for the app: item, queue, transport), PlayItem (spans,
                      long-file entries), player bar, Now Playing, Space key
    Audio/            engines: AVPlayer, and AVAudioEngine fed by decoders for Ogg
                      (libopusfile, libvorbisfile) and WebM/Opus (own Matroska demuxer),
                      over HTTP Range
  Info.plist          only what build settings cannot say (App Transport Security)
EPTests/              unit tests (Swift Testing) against StubTransport
EPUITests/            XCUITest: harness support (Support/), screenshot Scenarios, flow tests
Packages/EPAPI/       the API client (local Swift package; Generated/ is checked in)
Packages/EPAPIGenerator/  tools that generate it (not part of the app build)
scripts/              build, run, test, generate-api wrappers; ui-test/uitest (the harness)
```

Later features go in `EP/<Feature>/`, each with its `@Observable` store(s) and its views. No extra
layers: views read stores from the environment, stores call the generated client.

## Build, run, test (from the repo root)

```sh
app/scripts/build.sh                          # Debug build → app/build/DerivedData/…/EP.app
app/scripts/run.sh http://127.0.0.1:18000     # run against a server (for this run only)
app/scripts/run.sh                            # run against the saved address (default localhost:8000)
app/scripts/test.sh                           # unit tests
app/scripts/test.sh -only-testing:EPTests/AppSettingsTests   # extra arguments go to xcodebuild
app/scripts/generate-api.sh                   # after server/openapi.json changed
```

Always build through the scripts: they share one derived-data folder
(`app/build/DerivedData`), so the packages and the API client (~39k generated lines) are
compiled once and every later build only recompiles what changed. A clean build takes
about 30 s on an idle machine, a no-change build a few seconds. Do not delete
`app/build` or pass `clean` without a reason.

UI tests and screenshots go through the harness, `app/scripts/ui-test/uitest`: a private
seeded backend, named screenshot scenarios and XCUITest flow tests. Use it sparingly and
read [`scripts/ui-test/README.md`](scripts/ui-test/README.md) first. Never point the app at
the dev database for experiments.

## Server address and isolation

`AppSettings.serverURL` (UserDefaults key `serverURL`, default `http://localhost:8000`).
A server with HTTP Basic auth (`EP_AUTH_USERNAME`) takes the credentials in the address,
`http://user:password@host:port`: URLSession and AVFoundation answer the 401 with them,
the relay's WebSockets send them as a header (`RelayClient.webSocketRequest`).
For one run, `EP_SERVER_URL=<url>` or the launch argument `-serverURL <url>` overrides
it; an overridden address is never saved. `-ApplePersistenceIgnoreState YES` keeps
window restoration out of the way. Two more launch arguments exist for deterministic
screenshots (`EP/App/LaunchOptions.swift`): `-windowSize 1280x800` and
`-appearance light|dark`.

Debug builds (everything the scripts and unit tests build) are a separate app,
`de.ndreke.ep.debug`; Release builds are `de.ndreke.ep`. So everything a test or agent
run stores (window frames, scene storage, settings, saved state) lives in the
`de.ndreke.ep.debug` domain and never touches the real app's preferences. A run that
needs fresh state clears that domain first (`defaults delete de.ndreke.ep.debug`), never
`de.ndreke.ep`. The harness runs its own copy of the Debug app with bundle id
`de.ndreke.ep.uitest`, so it touches neither domain. As the unit tests' host the app does not connect to any server. App Transport Security allows plain HTTP only to
local hosts (`NSAllowsLocalNetworking`: localhost, IP addresses, `.local`, unqualified
names).

## The API client

- Generated ahead of time from `server/openapi.json` into
  `Packages/EPAPI/Sources/EPAPI/Generated/` and checked in, so the app build never builds
  or runs the generator. When the server's document changes, run
  `app/scripts/generate-api.sh` and commit the result together with the Swift changes
  it needs; `OpenAPIDocumentTests` (EPTests) fails while the client is stale: when the
  document or the generator's inputs (normalizer, configuration, Package.resolved)
  changed. Never edit
  the generated files.
- Never read the generated files either (about 45,000 lines; the root `.ignore` keeps them
  out of searches): an API schema `PlaylistRead` is `Components.Schemas.PlaylistRead`
  (fields in camelCase, `type` as `_type`), an operation `list_playlists` is
  `client.listPlaylists(...)` with `Operations.ListPlaylists.Input`/`Output`. What a schema
  holds is in `server/ep/api/schemas.py`, or
  `jq '.components.schemas.PlaylistRead' server/openapi.json`; an endpoint is in its
  router (`server/ep/api/playlists.py`), or `jq '.paths["/api/playlists"]' server/openapi.json`.
- swift-openapi-generator 1.x supports nullability only as `type: [X, "null"]` and leaves
  out every property or parameter written `anyOf: [X, {"type": "null"}]` (how the server
  writes nullable values, with a generation warning). The script therefore runs
  `EPOpenAPINormalize` (Packages/EPAPIGenerator) first, which turns them into optional
  properties, and fails on any generator warning. This is a Swift-side concern: the
  server's document stays as it is.
- Generated enums are closed (one unknown value fails the whole response). The schemas a
  newer server may extend (`openEnums` in `EPOpenAPINormalize`: `IssueKind`, `JobState`,
  `Choice`, `MusicBrainzLookup`, `MatchCandidateReason`) are rewritten into the generator's documented open-enum pattern: the closed
  enum becomes `Known<Name>` (also what query parameters take), `<Name>` a struct with the
  known case or the raw string. `OpenEnum.swift` adds `known` (nil: unknown), `rawValue`,
  `init(_ known:)` and `==` with a known case; `switch` on `.known`, with a generic branch.
- `Client.ep(serverURL:transport:)` is the configured client (fractional-second
  timestamps, explicit nulls). The app has one, `ServerConnection.client`.
- The API is under `/api` on the server address (`/api/artists`; the document's paths
  say so, and paths the API returns, `cover_url`, `stream_url`, start with it). The one
  path the app builds itself is the relay's WebSockets (`/api/relay/control`,
  `/api/relay/streams/<id>`, `RelayClient`); unit tests' stub routes are full paths too.
- A new call: use the generated method (`try await connection.client.listArtists(...)`,
  idiomatic names from the operation IDs), then `.ok.body.json`. No hand-written DTOs.
- Clearing a field in a PATCH (JSON `null`):
  ```swift
  try await withExplicitNulls(Components.Schemas.RecordingUpdate.CodingKeys.preferredSourceId) {
      try await client.updateRecording(path: .init(id: id), body: .json(.init()))
  }
  ```
- Tests stub the transport (`EPTests/StubTransport.swift`), never the network.

## Conventions

- **Tokens**: every colour, font, radius, row height and size comes from
  `EP/Design/Tokens.swift`. Add a token there rather than a literal in a view.
  Selection and accent follow the system accent colour.
- **Layout**: list columns, detail panels and the player bar use `ColumnGrid` with a
  `ColumnSpec` (the design's CSS `minmax(min, fr)` grids), so panels line up with columns.
- **Display formatting**: what several features show the same way (durations, counts,
  years and days, relative times; file locations: `RepositoryURI`) is `Format` in `EP/Design/Format.swift`. A
  feature's own formatting, and its display extensions on the generated types
  (`displayName`, labels, titles, the strings a row shows), live in one
  `EP/<Feature>/<Feature>Format.swift` (Library, Sources, Radio, Details, Settings, Import;
  formatters a feature needs beyond extensions go in its `enum <Feature>Format` there), so
  each type's display extensions are in exactly one file; extensions that are not display (inits, navigation, predicates)
  stay with the code that uses them. Numbers follow the user's locale.
- **Row alignment** (`Design/RowAlignment.swift`): a row's texts share one baseline
  (`TextRow`, an `HStack` on `.firstTextBaseline`); icons and small buttons in it use
  `centeredOnText()`; covers, two-line blocks and controls are centred on the row.
  `ColumnGrid` centres its cells and reports its first cell's baseline.
- **Accessibility**: every interactive control gets `.accessibilityIdentifier` and a
  label (the design's aria-label text where it gives one). Identifiers are
  `area.element[.detail]` in lowerCamelCase segments: `toolbar.back`, `toolbar.section`,
  `artists.column`, `detail.artist.collapse`, `connection.retry`, `settings.serverURL`.
  Rows: `area.row.<id>` with the entity ID (`artists.row.<artist>`,
  `releaseGroups.row.<release group>` (also under `releaseGroups.appearsOn`) and
  `releaseGroups.row.looseTracks`,
  `tracks.row.<track>`, or `<recording>` among loose tracks). Areas so far: `toolbar`,
  `settings` (`.serverURL`, `.retry`, `.connectionStatus`, `.serverInfo`,
  `.repositories` with `.message`, `.error`, and `settings.repository.<name>` with
  `.role`, `.status`, `.scan`), `empty` (`empty.library`, `.import`, `.repositories`), `connection` (`.banner`, `.countdown`, `.retry`,
  `.settings`), `player` (`player.bar`, `.title`, `.playPause`, `.scrubber`, `.queue`,
  `.notice`, …), `detail` (`detail.<artist|album|track|episode>` with `.title`,
  `.collapse`, `.note`, `.note.editor`, `.note.status`, `.note.conflict` (`.keepMine`,
  `.useTheirs`), `.tags`, `.tag.<tag>` (`.remove`), `.addTag` (`.suggestions.row.<n>`),
  `.linkedFrom`, `.backlink.<entity>`, `.radio.<entry>` (`.play`), `.playlists` (`.add`,
  `.playlists.playlist.<playlist>` with `.remove`)), the Playlists view's columns
  `playlists` (`.new`, `.list`, `.row.<playlist>`) and `playlistItems` (`.add`, `.list`,
  `.row.<item>`, `.error`), the name prompt `playlistName` (`.field`, `.save`, `.cancel`), the "Add…" sheet
  `playlistAdd` (`.sheet`, `.field`, `.results`, `.row.<recording mbid>` with `.add`, `.added`,
  `.error`; `.error`, `.done`), `linkSuggestions`
  (`.row.<n>`, `.newArtist`, `.newOther`, `.searchMusicBrainz`), one per
  list column (`artists`, `releaseGroups`, `tracks`, `shows`, `episodes`, `tracklist`;
  the column itself is `<area>.column`, its header `<area>.header`), the Radio panels
  `detail.episode` or `detail.show` and `detail.radioTrack` (`.title`, `.collapse`, the
  sections as in the Library's panels; `detail.radioTrack.unmatched` for an entry without
  a recording), `search` (`.palette`, `.field`, `.tag`,
  `.group.<topHit|tracks|albums|artists|radio>`, `.row.<n>`), `sources` (`.popover`,
  `.option.<source>`, `.open.<source>`, `.add` with `.link`, `.confirm`, `.useDefault`,
  `.error`), the sheets
  `edit.album` / `edit.artist` / `edit.track` (`.title`, `.name`, `.credit`, `.date`,
  `.save`, `.cancel`, `.detach`), `create`, `musicBrainz`, `musicBrainzAlbum` (`.sheet`,
  `.field`, `.results`, `.row.<release mbid>`, `.error`, `.cancel`, `.add`) and `repoint`; the import sheet
`import` (`.sheet`, `.musicBrainzAlbum`, `.link`, `.kind`, `.start`, `.error`, `.jobs`,
`.stages`, `.done`, `.actionError`, `.job.<job>` with `.review`, `.retry`, `.dismiss`,
`.cancel`, `.showExisting`, `.toggleLog`, `.log`, `.detail`, `.created` with
`.created.<entity>`; the toast `import.toast`
with `.open`, `.close`), the toolbar's `toolbar.import` (its label says the badge), and
the review sheet `review` (`.sheet`, `.title`, `.headline`, `.filter`, `.questions`,
`.row.<issue id>`, `.detail`, `.eyebrow`, `.question`, `.comparison`, `.options`,
`.option.<choice>:<candidate>`, `.search` with `.field` and `.row.<n>`, `.later`,
`.confirm`, `.error`), the match review sheet `matchReview` (`.sheet`, `.title`,
`.headline`, `.addAlbum`, `.entries`, `.row.<episode track id>`, `.detail`, `.eyebrow`,
`.play`, `.question`, `.candidates`, `.candidate.<candidate id>`, `.accept`, `.reject`,
`.search` with `.field` and `.run`, `.error`, `.done`, `.empty`, `.message`) and the import
sheet's `import.matchReview`. Containers a test needs to find (columns,
  panels, banner, player bar) use `.accessibilityElement(children: .contain)` plus an
  identifier, so their controls stay reachable. Identifiers are API for the harness; do
  not rename them casually.
- **State**: `@Observable` stores, injected with `.environment(...)`. App-wide stores
  (`ServerConnection`, `Player`, `PlaylistStore`, `ImportStore`, …) are made by `EPApp`.
  Everything of one main window is its `WindowModel` (`Shell/`), made by `EPApp` per
  window and kept by `MainWindow` as `@State`: the window's stores (`WindowNavigation`,
  `ArtistList`, `LibraryBrowser`, `RadioBrowser`, `PlaylistBrowser`, `SearchStore`, the
  detail panels' `DetailPanelsModel`), the sheet, the playlist name prompt, whether search
  is open, and the window's actions. `MainWindow` is layout: it puts the model and its
  stores into the environment, calls the model on connect, activation and selection
  changes, and keeps in `@SceneStorage` what window restoration needs (section, panel
  height, collapsed). Views read the stores they show, and `@Environment(WindowModel.self)
  private var window: WindowModel?` for actions (nil outside a main window: disabled).
  Menu commands reach the key window's model through `@FocusedValue(\.window)`
  (`focusedSceneValue`); ⌥⌘D's binding and ⌘E's `editSelection` are focused values of
  their own (scene storage of the view; the focused list).
- **Opening things**: note links, backlinks, radio appearances, tracklist links and
  search results call `WindowModel.open(_:newWindow:)`: Library entities through
  `LibraryBrowser.navigate(to:)`, radio shows, episodes and entries through
  `RadioBrowser.navigate(to:)`, or a new main window (⌥⌘-click;
  `WindowGroup(for: WindowTarget.self)`). A tag click calls `showTag(_:)`: the search
  palette filtered to the tag. Sheets (edit, create by hand, MusicBrainz,
  import, review) go through `present(_:)` / `openImport(link:)` (`WindowSheet`); ⌘E edits
  the focused list's selection (`editSelection`), the track's state icon or
  "Sources…" opens the sources popover.
- **Edits**: forms (`EditForms.swift`) compare with what was loaded and send only what
  changed; a cleared nullable field is an explicit `null` (`withExplicitNulls` with the
  form's list of keys). Audio files are never written; the window reloads after a save.
- **Notes**: the body is edited as stored (`[[type:uuid|Display]]`), styled by attributes
  only; ranges are UTF-16 (`NSRange`), as the API counts. A track's note and tags are its
  recording's. `NoteDocument` saves 1 s after the last edit with `base_updated_at`; a 409
  keeps the edit and asks (Keep Mine / Use Theirs); notes are read-only while unreachable.
- **Navigation**: each window has one history across both views (`WindowNavigation`,
  `Shell/`): an entry is the view shown plus where the Library and the Radio view are, so
  Back after following a tracklist link returns to the Radio view at that entry, and
  switching views is an entry too. Anything that shows an entity in the Library (links,
  search results, the player's title, artist and album) calls
  `LibraryBrowser.navigate(to:)`, which resolves the artist → album → track path and
  records it; radio shows, episodes and entries go through `RadioBrowser.navigate(to:)`.
  The player's title (and ⌘L) shows an episode played from the Radio view there, at the
  entry playing, and anything else in the Library. Playing goes
  through `LibraryBrowser.play(_:)` (`onPlay`, wired to the player by `WindowModel`).
- **Sharing**: "Copy Public Link" (the context menus of an album, a track, a playlist
  and a playlist item with a recording; ⇧⌘C in the search palette on an album or track)
  copies the link `GET /api/share-links/{kind}/{id}` returns
  (`WindowModel.copyPublicLink`); the app never builds share links. It is offered only
  while the server's `ServerRead.sharing` is true (`ServerConnection.sharing`). A failure
  beeps; a 409 (sharing turned off) asks the server again, so the item goes.
- **Imports**: `ImportStore` polls `GET /api/imports/summary` only while a job is queued or
  running (and once on connect, window activation and after a start, review or action),
  reloads `GET /api/imports` when the summary changes, toasts a job that reached done, failed
  or needs review, and bumps `libraryChanges` (windows reload) when one put rows into the
  library. A job row's line says what its last apply created ("10 tracks · 1 new artist";
  loose recordings, a single video's, count as tracks), and below it chips for what it
  created (`created_entities`: the album, loose recordings, new artists; none for older
  jobs) show each in the Library, as "Show existing" does (the sheet closes,
  `WindowModel.open(_:)`). The app imports links only: files live in the server's repositories (set in
  its settings) and are never named by a path, here or on the server, but by an
  `ep://<repository>/<path>` URI, shown as "music › Artist/Album/01.flac"
  (`RepositoryURI`); what is in a repository is imported by its watcher, or by Scan in
  Settings (`POST /api/repositories/{name}/scan`). The
  review sheet works for any issue kind: the kinds it has words for get a question, any
  other (also one this app does not know) shows its message and its known choices. A
  job queued again after review shows the answers given (`Issue.answer`) above the log of
  its expanded row. ⇧⌘I opens the sheet for its jobs (Return reviews
  the newest job waiting); ⌘V with a link (not in a text field) opens it with the link.
  Radio entries whose MusicBrainz lookup kept candidates (`GET /api/match-review`, counted
  by the summary's `match_review`) are reviewed in the match review sheet (⌥⇧⌘I, or the
  import sheet's "N matches to review"): ↑↓ entry, 1–9 candidate, ↩ accept (with its
  album unless A turns that off), ⌫ none of these, / search MusicBrainz, Space plays the
  entry's slice of the episode (`ReviewPreview`). Accepting bumps `libraryChanges`.
- **Playback**: `Player` (in the environment of every window) plays what
  `LibraryBrowser.play(_:)` asks for and, for the Radio view, `playEpisode(_:from:)`.
  An item is a span of one file streamed from `GET /api/sources/{id}/stream`; a
  single-file album or an episode is one item whose entries (tracks, tracklist) give
  the marks, the title and previous/next. `AudioOutput` picks the engine from the
  file's `PlaybackRead.mediaType` (the stream's `Content-Type`), before fetching
  anything: AVPlayer for what AVFoundation plays, `DecodingEngine` for Ogg
  (Opus, Vorbis) and WebM/Opus. Ogg goes through Xiph's libopusfile and libvorbisfile
  (`OpusFileDecoder`, `VorbisFileDecoder`; the codec from the first page), prebuilt as
  sbooth's Swift packages `ogg-binary-xcframework`, `opus-binary-xcframework` (libopus
  with libopusfile) and `vorbis-binary-xcframework` (libvorbis with libvorbisfile), BSD
  licensed, pinned to exact versions in the project. They open a file from its headers
  and last page and seek by bisection, so a 2-hour episode starts after about 1.5 MB;
  AudioToolbox, which reads Ogg too, walked every page of the file first (all of it over
  HTTP before the first sound). WebM/Opus is demuxed by the app itself and decoded with
  AudioToolbox. Unit tests generate Ogg/WebM fixtures with `ffmpeg` (skipped without it).
- **States**: while the server does not answer, the window shows the banner with a
  countdown to the next attempt (`ServerConnection.retryAt`) and keeps what it loaded
  at 55 % opacity; notes are read-only. A cold start without a server has no data
  (nothing is cached). A connected server whose counts are all zero shows the empty
  library in place of the Library's columns. Lists show a skeleton only after
  300 ms (`DelayedSkeleton`, the note's own).
- **Selection**: every list's table always holds the true selection (`shownSelection`; handing
  it none while unfocused lost clicks); the unfocused list's selected row also draws
  `--selsoft` itself (`softSelection`). An artist shown by navigation that the filter hides
  clears the filter, then shows radio-only artists.
- **Menus**: Go (Back ⌘[, Forward ⌘]), File (New Artist/Album/Recording…, Import… ⇧⌘I,
  Add Album from MusicBrainz… (metadata only; also the import sheet's button), Review Matches… ⌥⇧⌘I, Import Link from Clipboard — ⌘V outside text fields), Edit (Edit… ⌘E, Search… ⌘K,
  Find… ⌘F), View (Library ⌘1, Radio ⌘2, Playlists ⌘3, Hide/Show Detail Panels ⌥⌘D), Controls
  (Play/Pause — Space outside text fields and sheets, Next, Previous, Show Playing ⌘L),
  Settings… ⌘,. Space in the review sheet previews the incoming track.
- **Tests**: Swift Testing; happy path and the most important failures only.
- Formatting: `swift format` (toolchain) with `.swift-format` in this directory.
