import AppKit
import SwiftUI

/// Quitting waits for the notes being saved; edits that cannot be saved (changed elsewhere,
/// server unreachable) are never dropped without asking.
final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !NoteDocument.unsaved.isEmpty else { return .terminateNow }
        Task { @MainActor in
            let saved = await NoteDocument.settleUnsaved(timeout: .seconds(5))
            sender.reply(toApplicationShouldTerminate: saved || Self.confirmDiscard(NoteDocument.unsaved.count))
        }
        return .terminateLater
    }

    private static func confirmDiscard(_ count: Int) -> Bool {
        let alert = NSAlert()
        alert.messageText = String(localized: "Some notes are not saved")
        alert.informativeText = String(
            localized:
                "\(count) note(s) could not be saved: they were changed elsewhere or the server cannot be reached. Quitting now loses these edits."
        )
        alert.addButton(withTitle: String(localized: "Cancel"))
        alert.addButton(withTitle: String(localized: "Quit Anyway"))
        return alert.runModal() == .alertSecondButtonReturn
    }
}

@main
struct EPApp: App {
    @NSApplicationDelegateAdaptor private var appDelegate: AppDelegate
    @State private var settings: AppSettings
    @State private var connection: ServerConnection
    @State private var covers: CoverImages
    /// The one player all windows share.
    @State private var player: Player
    /// The import queue all windows share (toolbar button, toasts, sheets).
    @State private var imports: ImportStore
    /// The server's repositories (Settings).
    @State private var repositories: Repositories
    /// The playlists all windows share.
    @State private var playlists: PlaylistStore
    /// Lends this Mac's connection to the server for Bandcamp and YouTube (Settings).
    @State private var relay: RelayClient

    init() {
        let settings = AppSettings()
        let connection = ServerConnection(serverURL: settings.serverURL)
        let player = Player(connection: connection, engine: AudioOutput(), defaults: .standard)
        _settings = State(initialValue: settings)
        _connection = State(initialValue: connection)
        _player = State(initialValue: player)
        let imports = ImportStore(connection: connection)
        _imports = State(initialValue: imports)
        let repositories = Repositories(connection: connection)
        // A scan's imports show in the import queue (and its toolbar badge) at once.
        repositories.onQueued = { [weak imports] in imports?.refresh() }
        _repositories = State(initialValue: repositories)
        _playlists = State(initialValue: PlaylistStore(connection: connection))
        let relay = RelayClient(connection: connection)
        _relay = State(initialValue: relay)
        let covers = CoverImages()
        _covers = State(initialValue: covers)
        LaunchOptions.applyAppearance()
        // As the unit tests' host the app stays offline: tests use their own stubs.
        if !Self.isUnitTestHost {
            player.nowPlaying = NowPlayingCenter(player: player, covers: covers, connection: connection)
            PlaybackKeys.install(player)
            Task { await connection.connect() }
            relay.start()
        }
    }

    /// True when the app was launched to host EPTests (not for UI tests, which launch it
    /// as a separate process).
    static let isUnitTestHost = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil

    var body: some Scene {
        WindowGroup("EP", id: "main", for: WindowTarget.self) { $target in
            MainWindow(
                model: WindowModel(
                    connection: connection, player: player, playlists: playlists, imports: imports,
                    initialTarget: target?.target)
            )
            .environment(settings)
            .environment(connection)
            .environment(covers)
            .environment(player)
            .environment(imports)
            .environment(playlists)
        }
        .defaultSize(LaunchOptions.windowSize)
        .windowToolbarStyle(.unified(showsTitle: false))
        .commands { AppCommands(player: player) }

        Settings {
            SettingsView()
                .environment(settings)
                .environment(connection)
                .environment(repositories)
                .environment(relay)
        }
    }
}

/// Menu bar additions. Commands act on the focused main window through focused values:
/// its `WindowModel` (nil while no main window is focused, which disables them).
struct AppCommands: Commands {
    let player: Player
    @FocusedValue(\.window) private var window
    @FocusedValue(\.detailPanelsCollapsed) private var detailPanelsCollapsed
    @FocusedValue(\.editSelection) private var editSelection

    var body: some Commands {
        CommandMenu("Go") {
            Button("Back") { window?.navigation.goBack() }
                .keyboardShortcut("[", modifiers: .command)
                .disabled(window?.navigation.canGoBack != true)
            Button("Forward") { window?.navigation.goForward() }
                .keyboardShortcut("]", modifiers: .command)
                .disabled(window?.navigation.canGoForward != true)
        }
        CommandGroup(after: .newItem) {
            Divider()
            Button("New Artist…") { window?.newEntity(.artist) }
                .disabled(window == nil)
            Button("New Album…") { window?.newEntity(.album) }
                .disabled(window == nil)
            Button("New Recording…") { window?.newEntity(.recording) }
                .disabled(window == nil)
            Divider()
            // ⇧⌘I: the import sheet with its jobs; Return then reviews the newest job
            // waiting for a decision.
            Button("Import…") { window?.openImports() }
                .keyboardShortcut("i", modifiers: [.command, .shift])
                .disabled(window == nil)
            Button("Add Album from MusicBrainz…") { window?.openMusicBrainzAlbum() }
                .disabled(window == nil)
            Button("Review Matches…") { window?.openMatchReview() }
                .keyboardShortcut("i", modifiers: [.command, .shift, .option])
                .disabled(window == nil)
            // ⌘V outside text fields does this (`PasteLinkMonitor`); Edit ▸ Paste keeps ⌘V.
            Button("Import Link from Clipboard") { window?.importClipboardLink() }
                .disabled(window == nil)
        }
        // ⌘E edits the selection of the focused list.
        CommandGroup(after: .pasteboard) {
            Divider()
            Button("Edit…") { editSelection?() }
                .keyboardShortcut("e", modifiers: .command)
                .disabled(editSelection == nil)
        }
        // ⌘K and ⌘F both open the search palette (in place of the text
        // Find commands, which no view here uses).
        CommandGroup(replacing: .textEditing) {
            Button("Search…") { window?.openSearch() }
                .keyboardShortcut("k", modifiers: .command)
                .disabled(window == nil)
            Button("Find…") { window?.openSearch() }
                .keyboardShortcut("f", modifiers: .command)
                .disabled(window == nil)
        }
        CommandGroup(before: .toolbar) {
            Button("Library") { window?.navigation.show(section: .library) }
                .keyboardShortcut("1", modifiers: .command)
                .disabled(window == nil || window?.section == .library)
            Button("Radio") { window?.navigation.show(section: .radio) }
                .keyboardShortcut("2", modifiers: .command)
                .disabled(window == nil || window?.section == .radio)
            Button("Playlists") { window?.navigation.show(section: .playlists) }
                .keyboardShortcut("3", modifiers: .command)
                .disabled(window == nil || window?.section == .playlists)
            Divider()
        }
        CommandGroup(after: .toolbar) {
            Button(detailPanelsCollapsed?.wrappedValue == true ? "Show Detail Panels" : "Hide Detail Panels") {
                detailPanelsCollapsed?.wrappedValue.toggle()
            }
            .keyboardShortcut("d", modifiers: [.command, .option])
            .disabled(detailPanelsCollapsed == nil)
            Divider()
        }
        // Space plays and pauses outside text fields (`PlaybackKeys`); a menu key
        // equivalent would also take it from text fields, so these items have none.
        CommandMenu("Controls") {
            Button(player.isPlaying ? "Pause" : "Play") { player.togglePlayPause() }
                .disabled(player.current == nil)
            Button("Next") { player.next() }
                .disabled(player.current == nil)
            Button("Previous") { player.previous() }
                .disabled(player.current == nil)
            Divider()
            Button("Show Playing") { window?.showPlaying() }
                .keyboardShortcut("l", modifiers: .command)
                .disabled(window == nil || !player.canShowPlaying)
        }
    }
}

extension FocusedValues {
    /// The focused main window: its history (Back / Forward), view switch (⌘1, ⌘2, ⌘3),
    /// search palette (⌘K, ⌘F), Show playing (⌘L), import sheet (⇧⌘I) and New… sheets.
    @Entry var window: WindowModel?
    /// Whether the focused main window's detail panels are collapsed (⌥⌘D); scene storage
    /// of the window's view, so a binding of its own.
    @Entry var detailPanelsCollapsed: Binding<Bool>?
    /// Edits what is selected in the focused list (⌘E); set by the list while it has focus.
    @Entry var editSelection: (() -> Void)?
}
