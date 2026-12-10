import EPAPI
import SwiftUI
import UniformTypeIdentifiers

/// The Playlists view: the playlists on the left, the chosen playlist's items on the
/// right. Items are dragged to reorder; Delete removes the selected item; double-click or
/// Return plays from it, the rest of the playlist queued ("Play Playlist" in an item's
/// context menu, a playlist's double-click or "Play" play it from the start). The items' "Add…" adds tracks from MusicBrainz.
/// A track dragged onto a playlist on the left (an item of another playlist, a Library or
/// radio track, what the player bar shows; from any window) is added to it at the end.
struct PlaylistColumns: View {
    var body: some View {
        ColumnGrid(spec: .playlists) {
            ListColumn(id: "playlists", label: "Playlists", background: Palette.side) {
                PlaylistsColumn()
            }
            ListColumn(id: "playlistItems", label: "Playlist", trailingBorder: false) {
                PlaylistItemsColumn()
            }
        }
    }
}

// MARK: - Playlists

private struct PlaylistsColumn: View {
    @Environment(PlaylistBrowser.self) private var browser
    @Environment(WindowModel.self) private var window: WindowModel?
    @State private var deleting: Components.Schemas.PlaylistRead?
    /// The playlist an item is dragged over.
    @State private var dropTarget: String?
    @FocusState private var focused: Bool

    private var store: PlaylistStore { browser.store }

    var body: some View {
        VStack(spacing: 0) {
            ColumnHeader(id: "playlists", title: String(localized: "Playlists"), meta: nil) {
                Button {
                    window?.askPlaylistName(PlaylistNamePrompt(purpose: .create(adding: nil)))
                } label: {
                    Image(systemName: "plus")
                        .font(Typography.glyphButton)
                        .foregroundStyle(Palette.text2)
                        .frame(width: 22, height: 22)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("New Playlist")
                .accessibilityLabel("New Playlist")
                .accessibilityIdentifier("playlists.new")
            }
            content
        }
        .confirmationDialog(
            "Delete “\(deleting?.name ?? "")”?",
            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } })
        ) {
            Button("Delete Playlist", role: .destructive) {
                guard let playlist = deleting else { return }
                if browser.location.playlistID == playlist.id { browser.select(playlist: nil) }
                Task { await store.delete(playlist.id) }
            }
        } message: {
            Text("The tracks stay in the library.")
        }
    }

    private var content: some View {
        ColumnContent(
            id: "playlists", phase: store.phase, isEmpty: store.playlists.isEmpty,
            emptyText: String(localized: "No playlists yet. Add tracks with “Add to Playlist” in their context menu."),
            rowHeight: RowHeight.artist, retry: { store.reload() }
        ) {
            list
        }
    }

    private var list: some View {
        List(selection: shownSelection(browser.location.playlistID) { browser.select(playlist: $0) }) {
            ForEach(store.playlists, id: \.id) { playlist in
                let selected = playlist.id == browser.location.playlistID
                PlaylistRow(playlist: playlist, emphasized: focused && selected)
                    .tag(playlist.id)
                    .softSelection(!focused && selected)
                    .overlay {
                        if dropTarget == playlist.id {
                            RoundedRectangle(cornerRadius: Radius.row).strokeBorder(Palette.accent, lineWidth: 2)
                        }
                    }
                    .onDrop(
                        of: [.epTrack],
                        isTargeted: Binding(
                            get: { dropTarget == playlist.id },
                            set: { targeted in
                                if targeted {
                                    dropTarget = playlist.id
                                } else if dropTarget == playlist.id {
                                    dropTarget = nil
                                }
                            })
                    ) { _ in
                        add(TrackDrag.dropped(), to: playlist.id)
                    }
                    .columnRow()
            }
        }
        .columnList(rowHeight: RowHeight.playlist, focused: $focused)
        .contextMenu(forSelectionType: String.self) { ids in
            if let playlist = ids.first.flatMap({ id in store.playlists.first { $0.id == id } }) {
                Button("Play") { play(playlist.id) }
                    .disabled(playlist.itemCount == 0)
                Divider()
                Button("Rename…") {
                    window?.askPlaylistName(PlaylistNamePrompt(purpose: .rename(id: playlist.id), name: playlist.name))
                }
                Button("Delete…") { deleting = playlist }
                if let window, window.canShare {
                    Divider()
                    Button("Copy Public Link") { Task { await window.copyPublicLink(.playlist, id: playlist.id) } }
                }
            }
        } primaryAction: { ids in
            if let id = ids.first { play(id) }
        }
        .onDeleteCommand {
            deleting = browser.location.playlistID.flatMap { id in store.playlists.first { $0.id == id } }
        }
        .accessibilityIdentifier("playlists.list")
    }

    /// Adds dropped tracks, in turn, at the end; a playlist takes no drop of its own items.
    private func add(_ drags: [TrackDrag], to id: String) -> Bool {
        let items = drags.filter { $0.playlistID != id }.map(\.item)
        guard !items.isEmpty else { return false }
        Task {
            for item in items { await store.add(item, to: id) }
        }
        return true
    }

    private func play(_ id: String) {
        browser.select(playlist: id)
        Task {
            if store.details[id] == nil {
                store.load(id)
                await store.settle()
            }
            browser.play()
        }
    }
}

private struct PlaylistRow: View {
    let playlist: Components.Schemas.PlaylistRead
    let emphasized: Bool

    var body: some View {
        let colors = RowForeground(emphasized: emphasized)
        TextRow(spacing: 8) {
            Image(systemName: "music.note.list")
                .font(Typography.glyphMeta)
                .foregroundStyle(colors.tertiary)
                .centeredOnText()
                .accessibilityHidden(true)
            Text(playlist.name)
                .font(Typography.body)
                .foregroundStyle(colors.primary)
                .lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(Format.count(playlist.itemCount))
                .font(Typography.meta)
                .monospacedDigit()
                .foregroundStyle(colors.tertiary)
        }
        .padding(.horizontal, Metrics.rowPadding)
        .frame(height: RowHeight.playlist)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("playlists.row.\(playlist.id)")
    }
}

// MARK: - Items

private struct PlaylistItemsColumn: View {
    @Environment(PlaylistBrowser.self) private var browser
    @Environment(WindowModel.self) private var window: WindowModel?
    @FocusState private var focused: Bool

    private var store: PlaylistStore { browser.store }

    var body: some View {
        VStack(spacing: 0) {
            header
            if let error = store.error {
                HStack {
                    Text(error).font(Typography.secondary).foregroundStyle(Palette.danger)
                    Spacer(minLength: 0)
                    Button("Dismiss") { store.dismissError() }.controlSize(.small)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .accessibilityIdentifier("playlistItems.error")
            }
            content
        }
    }

    @ViewBuilder private var header: some View {
        let playlist = browser.playlist
        ColumnHeader(
            id: "playlistItems", title: playlist?.name, meta: playlist.map(Self.meta), horizontalPadding: 14,
            metaPlacement: .afterTitle
        ) {
            if let id = browser.location.playlistID {
                Button("Add…") { window?.addToPlaylist(id) }
                    .buttonStyle(SmallBorderedButtonStyle())
                    .disabled(window == nil)
                    .help("Search MusicBrainz for tracks to add")
                    .accessibilityIdentifier("playlistItems.add")
            }
        }
    }

    /// "12 tracks · 54:10".
    static func meta(_ playlist: Components.Schemas.PlaylistDetail) -> String {
        let count =
            playlist.itemCount == 1
            ? String(localized: "1 track") : String(localized: "\(Format.count(playlist.itemCount)) tracks")
        return [count, playlist.lengthMs > 0 ? Format.duration(ms: playlist.lengthMs) : nil]
            .compactMap(\.self).joined(separator: " · ")
    }

    @ViewBuilder private var content: some View {
        if let id = browser.location.playlistID {
            if let playlist = browser.playlist {
                if playlist.items.isEmpty {
                    ColumnMessage(
                        id: "playlistItems",
                        text: String(
                            localized:
                                "Nothing in this playlist yet. Add tracks from the Library or the Radio view with “Add to Playlist”."
                        ))
                } else {
                    list(playlist)
                }
            } else if let error = store.detailErrors[id] {
                ColumnMessage(id: "playlistItems", text: error) { store.load(id) }
            } else {
                DelayedSkeleton(rowHeight: RowHeight.playlistItem)
            }
        } else {
            Color.clear
        }
    }

    private func list(_ playlist: Components.Schemas.PlaylistDetail) -> some View {
        List(selection: shownSelection(browser.location.itemID) { browser.select(item: $0) }) {
            ForEach(Array(playlist.items.enumerated()), id: \.element.id) { index, item in
                let selected = item.id == browser.location.itemID
                PlaylistItemRow(item: item, number: index + 1, emphasized: focused && selected)
                    .tag(item.id)
                    .itemProvider { TrackDrag(item, in: playlist.id)?.itemProvider }
                    .softSelection(!focused && selected)
                    .columnRow()
            }
            .onMove { source, destination in
                Task { await store.move(in: playlist.id, from: source, to: destination) }
            }
        }
        .columnList(rowHeight: RowHeight.playlistItem, focused: $focused)
        .contextMenu(forSelectionType: String.self) { ids in
            if let item = ids.first.flatMap({ id in playlist.items.first { $0.id == id } }) {
                Button("Play from Here") { browser.play(from: item.id) }
                    .disabled(item.playback == nil)
                Button("Play Playlist") { browser.play() }
                if let target = Self.target(of: item) {
                    Button(item.episodeTrack == nil ? "Show in Library" : "Show in Radio") {
                        window?.open(target, newWindow: false)
                    }
                }
                Divider()
                Button("Remove from Playlist") { remove(item.id, from: playlist) }
                if let window, window.canShare, let recording = Self.recordingID(of: item) {
                    Divider()
                    Button("Copy Public Link") { Task { await window.copyPublicLink(.track, id: recording) } }
                }
            }
        } primaryAction: { ids in
            if let id = ids.first { browser.play(from: id) }
        }
        .onDeleteCommand {
            if let id = browser.location.itemID { remove(id, from: playlist) }
        }
        .accessibilityIdentifier("playlistItems.list")
    }

    private func remove(_ itemID: String, from playlist: Components.Schemas.PlaylistDetail) {
        if browser.location.itemID == itemID { browser.select(item: nil) }
        Task { await store.remove([itemID], from: playlist.id) }
    }

    /// The recording an item's public link shares: a library item's, or the one an episode
    /// track is matched to (none for an unmatched radio entry).
    static func recordingID(of item: Components.Schemas.PlaylistItemRead) -> String? {
        item.recording?.id ?? item.episodeTrack?.track.recording?.id
    }

    /// Where an item is shown: an episode track in its episode, a library item in the Library.
    static func target(of item: Components.Schemas.PlaylistItemRead) -> OpenTarget? {
        if let radio = item.episodeTrack {
            return OpenTarget(
                entity: EntityRef(type: .radioEpisode, id: radio.episode.id), episodeTrackID: radio.track.id)
        }
        return item.recording.map { OpenTarget(entity: EntityRef(type: .recording, id: $0.id)) }
    }
}

private struct PlaylistItemRow: View {
    let item: Components.Schemas.PlaylistItemRead
    let number: Int
    let emphasized: Bool

    @Environment(WindowModel.self) private var window: WindowModel?

    /// Title, artist and where it is from (album, or show — episode).
    private static let textColumns = ColumnSpec(fractions: [1.3, 1, 1], minimums: [0, 0, 0], gap: 12)

    private var state: Components.Schemas.PlayState {
        if item.episodeTrack != nil { return item.playback == nil ? .noSource : .radioExcerpt }
        return item.recording?.playability.state ?? .noSource
    }

    /// The album's cover; for an episode track, that of an album its recording is on; for
    /// a recording on no album, its own (the picture in its file).
    private var coverPath: String? {
        item.releaseGroup?.coverUrl ?? item.episodeTrack?.track.coverUrl ?? item.recording?.coverUrl
    }

    /// The item's recording in the Library: a library item's, or the one an episode track is
    /// matched to. Its title and first artist link there.
    private var trackRef: EntityRef? {
        let id = item.recording?.id ?? item.episodeTrack?.track.recording?.id
        return id.map { EntityRef(type: .recording, id: $0) }
    }

    private var artistRef: EntityRef? {
        if let recording = item.recording { return EntityRef.firstArtist(of: recording.artistCredit) }
        return item.episodeTrack?.track.recording.flatMap { EntityRef.firstArtist(of: $0.artistCredit) }
    }

    private var origin: String {
        if let radio = item.episodeTrack { return "\(radio.show.name) — \(radio.episode.name)" }
        return item.releaseGroup?.title ?? ""
    }

    var body: some View {
        let colors = RowForeground(emphasized: emphasized)
        let dimmed = item.playback == nil
        TextRow(spacing: 0) {
            PlayStateIcon(state: state, emphasized: emphasized)
                .frame(width: Metrics.trackIconColumn, height: RowHeight.playlistItem)
                .help(state.label)
                .centeredOnText()
            Text("\(number)")
                .font(Typography.body)
                .monospacedDigit()
                .foregroundStyle(colors.tertiary)
                .frame(width: Metrics.trackNumberColumn - 6, alignment: .trailing)
                .padding(.trailing, 6)
            CoverThumbnail.row(coverPath)
                .padding(.trailing, 10)
                .centeredOnText()
                .accessibilityHidden(true)
            ColumnGrid(spec: Self.textColumns) {
                LibraryLinkText(
                    text: item.title, ref: trackRef, color: dimmed ? colors.tertiary : colors.primary,
                    emphasized: emphasized, label: String(localized: "Show track"),
                    id: "playlistItems.row.\(item.id).title"
                )
                LibraryLinkText(
                    text: item.artist, ref: artistRef, color: colors.secondary, emphasized: emphasized,
                    label: String(localized: "Show artist"), id: "playlistItems.row.\(item.id).artist"
                )
                Text(origin)
                    .font(Typography.secondary)
                    .foregroundStyle(colors.tertiary)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            Text(Format.duration(ms: item.lengthMs) ?? "")
                .font(Typography.meta)
                .monospacedDigit()
                .foregroundStyle(colors.tertiary)
                .frame(width: Metrics.trackLengthColumn, alignment: .trailing)
        }
        .padding(.horizontal, 6)
        .frame(height: RowHeight.playlistItem)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        // The links are folded into the row: VoiceOver reaches them as actions.
        .accessibilityActions {
            if let artistRef { Button("Show Artist") { open(artistRef) } }
            if let trackRef { Button("Show Track") { open(trackRef) } }
        }
        .accessibilityIdentifier("playlistItems.row.\(item.id)")
    }

    private func open(_ ref: EntityRef) {
        window?.open(OpenTarget(entity: ref), newWindow: false)
    }
}
