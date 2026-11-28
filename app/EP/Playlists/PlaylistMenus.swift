import EPAPI
import SwiftUI

/// Asks for a playlist's name (the window shows the prompt): a new playlist, perhaps with
/// something to add to it, or a new name for one.
struct PlaylistNamePrompt: Identifiable {
    enum Purpose {
        /// From the Playlists view's "+" (`adding` nil: show it) or a menu's "New Playlist…".
        case create(adding: Components.Schemas.PlaylistItemCreate?)
        case rename(id: String)
    }

    let id = UUID()
    var purpose: Purpose
    var name = ""
}

extension EnvironmentValues {
    /// Set by the main window: shows the playlist name prompt.
    @Entry var askPlaylistName: ((PlaylistNamePrompt) -> Void)?
    /// Set by the main window: shows a playlist in the Playlists view.
    @Entry var openPlaylist: ((String) -> Void)?
}

/// "Add to Playlist ▸": the playlists by name, then "New Playlist…". For context menus.
struct AddToPlaylistMenu: View {
    let item: Components.Schemas.PlaylistItemCreate

    @Environment(PlaylistStore.self) private var store
    @Environment(\.askPlaylistName) private var askName

    var body: some View {
        Menu("Add to Playlist") {
            PlaylistChoices(item: item, store: store, askName: askName)
        }
    }
}

private struct PlaylistChoices: View {
    let item: Components.Schemas.PlaylistItemCreate
    let store: PlaylistStore
    let askName: ((PlaylistNamePrompt) -> Void)?

    var body: some View {
        ForEach(store.playlists, id: \.id) { playlist in
            Button(playlist.name) { Task { await store.add(item, to: playlist.id) } }
        }
        if !store.playlists.isEmpty { Divider() }
        Button("New Playlist…") { askName?(PlaylistNamePrompt(purpose: .create(adding: item))) }
    }
}

/// The name prompt: a small sheet with a field, Cancel and Create (or Rename).
struct PlaylistNameSheet: View {
    let prompt: PlaylistNamePrompt
    let done: (String?) -> Void

    @State private var name: String

    init(prompt: PlaylistNamePrompt, done: @escaping (String?) -> Void) {
        self.prompt = prompt
        self.done = done
        _name = State(initialValue: prompt.name)
    }

    private var trimmed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }

    private var isRename: Bool {
        if case .rename = prompt.purpose { true } else { false }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(isRename ? "Rename Playlist" : "New Playlist").font(Typography.name)
            TextField("Name", text: $name, prompt: Text("Playlist name"))
                .textFieldStyle(.roundedBorder)
                .frame(width: 280)
                .onSubmit { if !trimmed.isEmpty { done(trimmed) } }
                .accessibilityIdentifier("playlistName.field")
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { done(nil) }
                    .keyboardShortcut(.cancelAction)
                    .accessibilityIdentifier("playlistName.cancel")
                Button(isRename ? "Rename" : "Create") { done(trimmed) }
                    .keyboardShortcut(.defaultAction)
                    .disabled(trimmed.isEmpty)
                    .accessibilityIdentifier("playlistName.save")
            }
        }
        .padding(20)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("playlistName")
    }
}

// MARK: - The track panel's section

/// PLAYLISTS · n (after Tags in the track panel): the playlists that hold the recording,
/// as chips (click: show the playlist; ×: take it out of that playlist), and an
/// "+ Add to playlist" menu.
struct PlaylistsSection: View {
    let recordingID: String
    let id: String

    @Environment(PlaylistStore.self) private var store
    @Environment(LibraryBrowser.self) private var browser
    @Environment(\.askPlaylistName) private var askName
    @Environment(\.openPlaylist) private var openPlaylist
    @State private var containing: [Components.Schemas.PlaylistRead] = []

    /// The selected track (its album comes along), else the recording on its own.
    private var item: Components.Schemas.PlaylistItemCreate {
        if let row = browser.selectedTrack, row.recordingID == recordingID { return .init(row: row) }
        return .init(recordingId: recordingID)
    }

    var body: some View {
        DetailSection(title: String(localized: "Playlists · \(containing.count)"), id: "\(id).playlists") {
            FlowLayout(spacing: 6) {
                ForEach(containing, id: \.id) { playlist in
                    PlaylistChip(
                        playlist: playlist, id: "\(id).playlists.playlist.\(playlist.id)",
                        open: { openPlaylist?(playlist.id) },
                        remove: { Task { await store.remove(playlist.matchingItemIds, from: playlist.id) } })
                }
                Menu {
                    PlaylistChoices(item: item, store: store, askName: askName)
                } label: {
                    Text("+ Add to playlist")
                        .font(Typography.body)
                        .foregroundStyle(Palette.text3)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .padding(.horizontal, 10)
                .frame(height: RowHeight.tagChip)
                .overlay(Capsule().strokeBorder(Palette.text3, style: StrokeStyle(lineWidth: 1, dash: [3, 2])))
                .accessibilityLabel("Add to playlist")
                .accessibilityIdentifier("\(id).playlists.add")
            }
        }
        .task(id: "\(recordingID) \(store.revision)") {
            if let found = await store.playlists(containing: recordingID), !Task.isCancelled {
                containing = found
            }
        }
    }
}

private struct PlaylistChip: View {
    let playlist: Components.Schemas.PlaylistRead
    let id: String
    let open: () -> Void
    let remove: () -> Void

    var body: some View {
        TextRow(spacing: 4) {
            Button(action: open) {
                Text(playlist.name)
                    .font(Typography.body)
                    .foregroundStyle(Palette.text)
            }
            .buttonStyle(.plain)
            .pointerStyle(.link)
            .help("Show the playlist")
            .accessibilityLabel("Playlist \(playlist.name)")
            .accessibilityIdentifier(id)
            Button(action: remove) {
                Image(systemName: "xmark")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(Palette.text3)
                    .frame(width: 18, height: 18)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .help("Remove from \(playlist.name)")
            .centeredOnText()
            .accessibilityLabel("Remove from playlist \(playlist.name)")
            .accessibilityIdentifier("\(id).remove")
        }
        .padding(.leading, 10)
        .padding(.trailing, 4)
        .frame(height: RowHeight.tagChip)
        .background(Palette.chip, in: Capsule())
    }
}
