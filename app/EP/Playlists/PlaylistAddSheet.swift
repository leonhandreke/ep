import EPAPI
import SwiftUI

/// The playlist header's "Add…": search MusicBrainz for tracks and add them to the
/// playlist, as metadata only — each with its whole album (`PlaylistTrackSearch`). Return
/// in the field searches; Return or a double-click on a hit, or its Add button, adds it.
/// The sheet stays open for more; Done closes it.
struct PlaylistAddSheet: View {
    let playlistID: String
    /// A track went in (its album may be new to the library).
    let added: () -> Void

    @Environment(ServerConnection.self) private var connection
    @Environment(PlaylistStore.self) private var playlists
    @Environment(\.dismiss) private var dismiss
    @State private var search: PlaylistTrackSearch?
    @State private var selection: String?
    @FocusState private var fieldFocused: Bool

    private var title: String {
        if let name = playlists.playlists.first(where: { $0.id == playlistID })?.name {
            return String(localized: "Add to “\(name)”")
        }
        return String(localized: "Add to Playlist")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title).font(Typography.sheetHeading)
            if let search { content(search) }
            footer
        }
        .padding(24)
        .frame(width: 760, height: 620)
        .onAppear {
            guard search == nil else { return }
            search = PlaylistTrackSearch(playlistID: playlistID, playlists: playlists, connection: connection)
            fieldFocused = true
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("playlistAdd.sheet")
    }

    @ViewBuilder private func content(_ search: PlaylistTrackSearch) -> some View {
        @Bindable var search = search
        HStack(spacing: 8) {
            TextField("Track, artist or album — e.g. “movement 1 pharoah sanders”", text: $search.query)
                .textFieldStyle(.roundedBorder)
                .focused($fieldFocused)
                .onSubmit { Task { await search.search() } }
                .accessibilityLabel("Search MusicBrainz for tracks")
                .accessibilityIdentifier("playlistAdd.field")
            if search.isSearching { ProgressView().controlSize(.small) }
        }
        List(selection: $selection) {
            ForEach(search.hits, id: \.mbid) { hit in
                PlaylistAddRow(hit: hit, state: search.states[hit.mbid], canAdd: search.canAdd(hit)) {
                    add(hit)
                }
                .tag(hit.mbid)
            }
        }
        .listStyle(.bordered)
        .contextMenu(forSelectionType: String.self) { _ in
        } primaryAction: { ids in
            if let hit = ids.first.flatMap({ id in search.hits.first { $0.mbid == id } }) { add(hit) }
        }
        .overlay {
            if search.hits.isEmpty, !search.isSearching {
                Text(search.searched == nil ? "Search MusicBrainz, then add tracks." : "Nothing found on MusicBrainz.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
            }
        }
        .accessibilityIdentifier("playlistAdd.results")
    }

    private var footer: some View {
        HStack {
            if let error = search?.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .accessibilityIdentifier("playlistAdd.error")
            } else {
                Text("Adds the track with its whole album to the library, as metadata only — no audio.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
            }
            Spacer()
            Button("Done") { dismiss() }
                .keyboardShortcut(.cancelAction)
                .accessibilityIdentifier("playlistAdd.done")
        }
    }

    private func add(_ hit: Components.Schemas.MusicBrainzTrackHitRead) {
        guard let search, search.canAdd(hit) else { return }
        Task {
            if await search.add(hit) { added() }
        }
    }
}

/// A track found on MusicBrainz: the album's cover, title, artist (and how many people
/// listened, ListenBrainz), the album it is added
/// from (title, year, type), length, what the library has, and its Add button or state.
private struct PlaylistAddRow: View {
    let hit: Components.Schemas.MusicBrainzTrackHitRead
    let state: PlaylistTrackSearch.AddState?
    let canAdd: Bool
    let add: () -> Void

    var body: some View {
        HStack(spacing: 10) {
            CoverThumbnail(path: hit.release?.coverUrl, size: Metrics.rowCover, radius: Radius.cover)
            VStack(alignment: .leading, spacing: 2) {
                TextRow(spacing: 6) {
                    Text(hit.title).font(Typography.name)
                    if !hit.disambiguation.isEmpty {
                        Text(hit.disambiguation).font(Typography.secondary).foregroundStyle(Palette.text3)
                    }
                }
                Text(hit.artistDetails).font(Typography.secondary).foregroundStyle(Palette.text2)
                if let release = hit.release {
                    Text(release.details).font(Typography.meta).foregroundStyle(Palette.text3)
                } else {
                    Text("On no release MusicBrainz has").font(Typography.meta).foregroundStyle(Palette.text3)
                }
                if case .failed(let message) = state {
                    Text(message)
                        .font(Typography.meta)
                        .foregroundStyle(Palette.danger)
                        .accessibilityIdentifier("playlistAdd.row.\(hit.mbid).error")
                }
            }
            .lineLimit(1)
            .frame(maxWidth: .infinity, alignment: .leading)
            if let hint = hit.libraryHint {
                Text(hint).font(Typography.meta).foregroundStyle(Palette.ok)
            }
            Text(Format.duration(ms: hit.lengthMs) ?? "")
                .font(Typography.meta)
                .monospacedDigit()
                .foregroundStyle(Palette.text3)
                .frame(width: Metrics.trackLengthColumn, alignment: .trailing)
            action
                .frame(width: 76, alignment: .trailing)
        }
        .padding(.vertical, Metrics.rowCoverGap)
        .opacity(hit.release == nil ? 0.6 : 1)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("playlistAdd.row.\(hit.mbid)")
    }

    @ViewBuilder private var action: some View {
        switch state {
        case .waiting, .adding:
            ProgressView().controlSize(.small)
                .accessibilityLabel("Adding")
        case .added:
            Label("Added", systemImage: "checkmark")
                .font(Typography.secondary)
                .foregroundStyle(Palette.ok)
                .accessibilityIdentifier("playlistAdd.row.\(hit.mbid).added")
        case .failed, nil:
            Button(state == nil ? "Add" : "Retry", action: add)
                .buttonStyle(SmallBorderedButtonStyle())
                .disabled(!canAdd)
                .help(hit.release == nil ? "MusicBrainz has no release to add it from." : "Add to the playlist")
                .accessibilityIdentifier("playlistAdd.row.\(hit.mbid).add")
        }
    }
}
