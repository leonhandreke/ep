import EPAPI
import SwiftUI

/// File ▸ Add Album from MusicBrainz… (and the import sheet's button): searches MusicBrainz
/// releases (`GET /api/musicbrainz/search?type=release`) and adds the chosen one to the
/// library as metadata only — its release group, tracks and recordings with its cover, no
/// audio (`POST /api/musicbrainz/import`). Searches run on Return (MusicBrainz allows one
/// request a second). An album the library has from this release is shown instead.
struct MusicBrainzAlbumSheet: View {
    /// The album added.
    let done: (CreatedEntity) -> Void
    /// Shows an album the library has (a hit's "Show in Library").
    let show: (EntityRef) -> Void

    @Environment(ServerConnection.self) private var connection
    @Environment(\.dismiss) private var dismiss
    @State private var search: MusicBrainzSearch?
    @State private var selection: String?
    @FocusState private var fieldFocused: Bool

    private var selected: Components.Schemas.MusicBrainzHitRead? {
        search?.hits.first { $0.mbid == selection }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Add Album from MusicBrainz").font(Typography.sheetHeading)
            if let search { content(search) }
            footer
        }
        .padding(24)
        .frame(width: 680, height: 580)
        .onAppear {
            guard search == nil else { return }
            search = MusicBrainzSearch(query: "", type: .release, connection: connection)
            fieldFocused = true
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("musicBrainzAlbum.sheet")
    }

    @ViewBuilder private func content(_ search: MusicBrainzSearch) -> some View {
        @Bindable var search = search
        HStack(spacing: 8) {
            TextField("Album title, artist or both", text: $search.query)
                .textFieldStyle(.roundedBorder)
                .focused($fieldFocused)
                .onSubmit { Task { await search.search() } }
                .accessibilityLabel("Search MusicBrainz")
                .accessibilityIdentifier("musicBrainzAlbum.field")
            if search.isSearching { ProgressView().controlSize(.small) }
        }
        List(selection: $selection) {
            ForEach(search.hits, id: \.mbid) { hit in
                MusicBrainzReleaseRow(hit: hit).tag(hit.mbid)
            }
        }
        .listStyle(.bordered)
        .contextMenu(forSelectionType: String.self) { _ in
        } primaryAction: { _ in
            confirm()
        }
        .overlay {
            if search.hits.isEmpty, !search.isSearching {
                Text(search.searched == nil ? "Search for an album, then add it." : "Nothing found on MusicBrainz.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
            }
        }
        .accessibilityIdentifier("musicBrainzAlbum.results")
    }

    private var footer: some View {
        HStack {
            if let error = search?.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .accessibilityIdentifier("musicBrainzAlbum.error")
            } else {
                Text("Adds the album’s tracks and cover only — no audio.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
            }
            Spacer()
            if search?.isImporting == true { ProgressView().controlSize(.small) }
            Button("Cancel", role: .cancel) { dismiss() }
                .keyboardShortcut(.cancelAction)
                .accessibilityIdentifier("musicBrainzAlbum.cancel")
            Button(selected?.libraryId != nil ? "Show in Library" : "Add to Library", action: confirm)
                .buttonStyle(.borderedProminent)
                .disabled(selected == nil || search?.isImporting == true)
                .accessibilityIdentifier("musicBrainzAlbum.add")
        }
    }

    /// Adds the selected album, or shows it if the library has it.
    private func confirm() {
        guard let search, let hit = selected, !search.isImporting else { return }
        if let id = hit.libraryId {
            dismiss()
            show(EntityRef(type: .releaseGroup, id: id))
            return
        }
        Task {
            guard let created = await search.add(hit) else { return }
            done(created)
            dismiss()
        }
    }
}

/// A release found on MusicBrainz: cover, title, artist, year, type, country, track count,
/// and whether the library has it.
private struct MusicBrainzReleaseRow: View {
    let hit: Components.Schemas.MusicBrainzHitRead

    var body: some View {
        HStack(spacing: 10) {
            CoverThumbnail(path: hit.coverUrl, size: Metrics.rowCover, radius: Radius.cover)
            VStack(alignment: .leading, spacing: 2) {
                TextRow(spacing: 6) {
                    Text(hit.title).font(Typography.name)
                    if !hit.disambiguation.isEmpty {
                        Text(hit.disambiguation).font(Typography.secondary).foregroundStyle(Palette.text3)
                    }
                }
                if let credit = hit.artistCredit, !credit.isEmpty {
                    Text(credit).font(Typography.secondary).foregroundStyle(Palette.text2)
                }
                Text(hit.releaseDetails).font(Typography.meta).foregroundStyle(Palette.text3)
            }
            .lineLimit(1)
            .frame(maxWidth: .infinity, alignment: .leading)
            if hit.libraryId != nil {
                Text("In library")
                    .font(Typography.meta)
                    .foregroundStyle(Palette.ok)
            }
        }
        .padding(.vertical, Metrics.rowCoverGap)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("musicBrainzAlbum.row.\(hit.mbid)")
    }
}
