import AppKit
import EPAPI
import Observation
import SwiftUI

/// One main window's state and actions (each window has its own): its
/// navigation history, the Library, Radio and Playlists browsers, the detail panels, the
/// search palette, the sheet and the playlist name prompt over it, and what the window
/// does (open a target here or in a new window, show playing, search, present sheets,
/// import, reload). `EPApp` makes one per window and `MainWindow` keeps it and lays it out;
/// views inside the window read it from the environment (optional: nil outside a main
/// window, e.g. in previews), the menu commands as the focused scene value `window`. The
/// app-wide stores (connection, player, playlists, imports) are shared by all windows.
@Observable
final class WindowModel {
    /// Tells this window apart for the import toast, which shows in the active window only.
    let id = UUID()
    /// The window's one navigation history, across the Library and the Radio view: the
    /// view shown and where each is.
    let navigation: WindowNavigation
    /// The Library: its artist list (filter, toggle) and its selection.
    let artists: ArtistList
    let browser: LibraryBrowser
    /// The Radio view: shows, episodes, tracklist.
    let radio: RadioBrowser
    /// The Playlists view (the playlists are the app's).
    let playlistBrowser: PlaylistBrowser
    /// The detail panels, following the selection.
    let details: DetailPanelsModel
    /// What the search palette (⌘K, ⌘F) searches; it keeps what was typed while closed.
    let search: SearchStore

    /// The edit, create, MusicBrainz, import or review sheet over this window.
    var sheet: WindowSheet?
    /// Whether the search palette is open.
    var searchOpen = false
    /// The playlist name prompt over this window.
    var playlistNamePrompt: PlaylistNamePrompt?
    /// What this window was opened to show (⌥⌘-click), shown once connected.
    @ObservationIgnored private var pendingTarget: OpenTarget?
    /// Opens another main window (⌥⌘-click); set by `MainWindow`, which has it from the
    /// environment.
    @ObservationIgnored var openWindow: OpenWindowAction?
    /// Where "Copy Public Link" puts the link (the general pasteboard; tests use their own).
    @ObservationIgnored var pasteboard = NSPasteboard.general

    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private let player: Player
    @ObservationIgnored private let imports: ImportStore

    init(
        connection: ServerConnection, player: Player, playlists: PlaylistStore, imports: ImportStore,
        initialTarget: OpenTarget? = nil
    ) {
        self.connection = connection
        self.player = player
        self.imports = imports
        pendingTarget = initialTarget
        let navigation = WindowNavigation()
        self.navigation = navigation
        let artists = ArtistList(connection: connection)
        self.artists = artists
        let browser = LibraryBrowser(connection: connection, navigation: navigation)
        browser.onPlay = { [weak player] in player?.play($0) }
        self.browser = browser
        // A note saved or deleted: the note icons of the rows that show it.
        details = DetailPanelsModel(connection: connection) { [weak artists, weak browser] ref, hasNote in
            if ref.type == .artist { artists?.setHasNote(hasNote, artistID: ref.id) }
            browser?.setHasNote(hasNote, for: ref)
        }
        let radio = RadioBrowser(connection: connection, navigation: navigation)
        radio.onPlay = { [weak player] episode, trackID in player?.playEpisode(episode, from: trackID) }
        self.radio = radio
        let playlistBrowser = PlaylistBrowser(store: playlists, navigation: navigation)
        playlistBrowser.onPlay = { [weak player] playlist, item in player?.play(playlist: playlist, from: item) }
        self.playlistBrowser = playlistBrowser
        search = SearchStore(connection: connection)
    }

    /// The view shown: part of the window's location.
    var section: AppSection { navigation.location.section }

    // MARK: - Loading

    // The server is the only source of truth and does not push: the window loads once
    // connected (again after being unreachable), and reloads when it becomes active and
    // when an import put something into the library.

    /// Everything this window shows, again; unsaved note edits are saved first.
    func reload() {
        NoteDocument.flushUnsaved()
        artists.reload()
        browser.reload()
        radio.reload()
        details.reload()
        playlistBrowser.reload()
    }

    /// Connected (on launch, or again after being unreachable); then what the window was
    /// opened to show.
    func connected() {
        reload()
        imports.refresh()
        openPendingTarget()
    }

    /// The window became the active one.
    func becameActive() {
        if connection.isConnected {
            reload()
            imports.refresh()
        }
        Task { await connection.refresh() }
    }

    /// A job put something into the library: what this window shows may have changed (the
    /// counts too: the empty library gives way to the columns).
    func libraryChanged() {
        reload()
        Task { await connection.refresh() }
    }

    // MARK: - Import toast

    /// Whether the import toast shows here (the active main window's).
    var showsToast: Bool { imports.showsToast(in: id) }

    /// The window appears active: the toast moves here.
    func claimToast() {
        imports.toastWindow = id
    }

    /// The window closed: no window shows the toast until another becomes active.
    func releaseToast() {
        if imports.toastWindow == id { imports.toastWindow = nil }
    }

    // MARK: - Opening

    /// Opens a link, backlink, search result, radio appearance or the player's title: here
    /// (the view switches with the navigation, one entry of the window's history), or in a
    /// new main window with its own history (⌥⌘-click).
    func open(_ target: OpenTarget, newWindow: Bool = false) {
        if newWindow {
            openWindow?(id: "main", value: WindowTarget(target: target))
        } else if let entity = target.entity.libraryEntity {
            browser.navigate(to: entity)
        } else {
            radio.navigate(to: target)
        }
    }

    /// What the window was opened to show (⌥⌘-click), once: after the first connect.
    func openPendingTarget() {
        guard let target = pendingTarget else { return }
        pendingTarget = nil
        open(target)
    }

    /// Something just created: shown in the Library.
    func show(_ created: CreatedEntity) {
        open(OpenTarget(entity: created.ref))
    }

    /// "Show playing" (⌘L, the player's title): an episode played from the Radio view in
    /// the Radio view at the entry playing; anything else in the Library. The view switches
    /// with the navigation, as one history entry.
    func showPlaying() {
        if let target = player.radioTarget {
            radio.navigate(to: target)
        } else if let target = player.libraryTarget {
            browser.navigate(to: target)
        }
    }

    // MARK: - Search

    /// Opens the search palette (⌘K, ⌘F, the toolbar's field).
    func openSearch() {
        if !searchOpen {
            search.filter(by: nil)
        }
        searchOpen = true
    }

    /// A click on a tag chip: the palette filtered to the tag, with nothing typed.
    func showTag(_ tag: Components.Schemas.TagRead) {
        search.update("")
        search.filter(by: tag)
        searchOpen = true
    }

    // MARK: - Playlists

    /// Shows the playlist name prompt (the Playlists view's "+", Rename…, "New Playlist…").
    func askPlaylistName(_ prompt: PlaylistNamePrompt) {
        playlistNamePrompt = prompt
    }

    /// Shows a playlist in the Playlists view (the track panel's playlist chips).
    func openPlaylist(_ id: String) {
        playlistBrowser.navigate(to: id)
    }

    /// The playlist header's "Add…": tracks from MusicBrainz into the playlist.
    func addToPlaylist(_ id: String) {
        sheet = WindowSheet(kind: .playlistAdd(playlistID: id))
    }

    /// The name prompt answered (nil: cancelled): a playlist created (shown when made in
    /// the Playlists view, else what was to be added goes in) or renamed.
    func answer(_ prompt: PlaylistNamePrompt, name: String?) {
        playlistNamePrompt = nil
        guard let name else { return }
        let browser = playlistBrowser
        let store = browser.store
        switch prompt.purpose {
        case .create(let item?):
            Task { await store.create(name: name, adding: item) }
        case .create(nil):
            Task {
                if let playlist = await store.create(name: name) { browser.navigate(to: playlist.id) }
            }
        case .rename(let id):
            Task { await store.rename(id, to: name) }
        }
    }

    // MARK: - Sharing

    /// Whether "Copy Public Link" is offered: the server makes share links.
    var canShare: Bool { connection.sharing }

    /// "Copy Public Link": asks the server for the public link to an album (release group),
    /// a track (recording) or a playlist and puts it on the pasteboard. The server builds
    /// the link; the app never does. A failure beeps: unreachable, the banner shows; sharing
    /// turned off (409), the server is asked again and the item goes; an entity gone (404),
    /// the window reloads.
    func copyPublicLink(_ kind: Components.Schemas.ShareKind, id: String) async {
        do {
            switch try await connection.client.getShareLink(path: .init(kind: kind, id: id)) {
            case .ok(let ok):
                let url = try ok.body.json.url
                pasteboard.clearContents()
                pasteboard.setString(url, forType: .string)
                return
            case .conflict: await connection.refresh()
            case .notFound: reload()
            default: break
            }
        } catch {
            if ServerConnection.isCancellation(error) { return }
            connection.reportFailure(error)
        }
        NSSound.beep()
    }

    // MARK: - Sheets

    /// Presents a sheet over this window (edit, create, MusicBrainz from the lists and the
    /// note editor).
    func present(_ sheet: WindowSheet) {
        self.sheet = sheet
    }

    /// The import sheet, with a link to start from (⌘V, a link-only track's Import…).
    func openImport(link: String?) {
        sheet = WindowSheet(kind: .importer(link: link))
    }

    /// File ▸ Import Link from Clipboard: the import sheet with the pasteboard's link, if
    /// it has one.
    func importClipboardLink() {
        if let link = PasteLinkMonitor.MonitorView.link(on: .general) { openImport(link: link) }
    }

    /// The import sheet opened for its jobs (⇧⌘I): the link field does not take the keyboard.
    func openImports() {
        sheet = WindowSheet(kind: .importer(link: nil, focusLink: false))
    }

    /// File ▸ Add Album from MusicBrainz…, the import sheet's button: an album added as
    /// metadata only.
    func openMusicBrainzAlbum() {
        sheet = WindowSheet(kind: .musicBrainzAlbum)
    }

    /// The match review sheet (File ▸ Review Matches…, the import sheet's button).
    func openMatchReview() {
        sheet = WindowSheet(kind: .matchReview)
    }

    /// The toast's button: a job to review opens its review sheet; any other shows the
    /// import sheet.
    func open(_ toast: ImportStore.Toast) {
        imports.dismissToast()
        if toast.kind == .review {
            sheet = WindowSheet(kind: .review(jobID: toast.jobID))
        } else {
            openImports()
        }
    }

    /// File ▸ New Artist… / Album… / Recording…: an album or recording is credited to the
    /// artist shown, to begin with.
    func newEntity(_ kind: Creator.Kind) {
        let credit =
            kind == .artist || section != .library
            ? [] : browser.artist.map { [CreditPart(artistID: $0.id, name: $0.name, joinPhrase: "")] } ?? []
        sheet = WindowSheet(kind: .create(kinds: [kind], name: "", credit: credit))
    }
}
