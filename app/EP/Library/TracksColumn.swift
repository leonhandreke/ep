import EPAPI
import SwiftUI

/// The tracks column: album title and meta with Play album, disc headings, and
/// 26 pt rows on the grid `22 54 26 1fr 160 46` (play state, markers, number, title, note,
/// length; the markers: played on the radio, in a playlist, has a note).
/// An album with nothing that plays gets a banner saying so. Double-click or Return
/// plays the track through `LibraryBrowser.play(_:)`.
struct TracksColumn: View {
    var focus: FocusState<LibraryColumn?>.Binding
    let moveLeft: () -> Void

    @Environment(LibraryBrowser.self) private var browser
    @Environment(Player.self) private var player
    @Environment(PlaylistStore.self) private var playlists
    /// The row whose sources popover is open (its state icon, or "Sources…").
    @State private var sourcesRowID: String?
    @Environment(WindowModel.self) private var window: WindowModel?

    var body: some View {
        VStack(spacing: 0) {
            header
            if let group = browser.releaseGroup, browser.location.album == .releaseGroup(group.id),
                let banner = NoPlayableBanner.text(for: group)
            {
                // Import… starts from the first track's link (the server says whether
                // it imports it).
                NoPlayableBanner(text: banner) {
                    window?.openImport(link: browser.tracks.lazy.compactMap { $0.playability.link?.url }.first)
                }
            }
            content
        }
        // A playlist changed (here or in the Playlists view): the playlist markers follow.
        .onChange(of: playlists.revision) { browser.reloadTracks() }
    }

    // MARK: - Header

    @ViewBuilder private var header: some View {
        switch browser.location.album {
        case .releaseGroup(let id):
            let group = browser.releaseGroup.flatMap { $0.id == id ? $0 : nil }
            ColumnHeader(
                id: "tracks", title: group?.title, meta: group.map(Self.meta), horizontalPadding: 14,
                metaPlacement: .afterTitle
            ) {
                Button("Play album") { browser.play(.album(id)) }
                    .buttonStyle(SmallBorderedButtonStyle())
                    .disabled(group == nil || group?.trackCount == 0)
                    .accessibilityLabel("Play album")
                    .accessibilityIdentifier("tracks.playAlbum")
            }
        case .looseTracks:
            let count = browser.artist?.counts.shownLooseRecordings
            ColumnHeader(
                id: "tracks", title: String(localized: "Loose tracks"),
                meta: count.map {
                    $0 == 1
                        ? String(localized: "1 recording on no release")
                        : String(localized: "\(Format.count($0)) recordings on no release")
                },
                horizontalPadding: 14, metaPlacement: .afterTitle
            ) { EmptyView() }
        case nil:
            ColumnHeader(id: "tracks", title: nil, meta: nil)
        }
    }

    /// "1997 · Album · 10 tracks · 43:35", a radio-only album (`ep.radio`) ending in
    /// "· known from radio only" like a radio-only artist's header.
    static func meta(_ group: Components.Schemas.ReleaseGroupDetail) -> String {
        let tracks =
            group.trackCount == 1
            ? String(localized: "1 track") : String(localized: "\(Format.count(group.trackCount)) tracks")
        return [
            Format.year(group.date), group._type.displayName, tracks,
            group.lengthMs > 0 ? Format.duration(ms: group.lengthMs) : nil,
            group.radioOnly ? String(localized: "known from radio only") : nil,
        ]
        .compactMap(\.self).joined(separator: " · ")
    }

    // MARK: - Rows

    @ViewBuilder private var content: some View {
        if browser.location.album == nil {
            Color.clear
        } else {
            ColumnContent(
                id: "tracks", phase: browser.tracksPhase, isEmpty: browser.tracks.isEmpty,
                emptyText: String(localized: "No tracks."), rowHeight: RowHeight.track, retry: { browser.reload() }
            ) {
                trackList
            }
        }
    }

    private var discs: [(disc: Int, rows: [TrackRow])] {
        Dictionary(grouping: browser.tracks, by: \.disc).sorted { $0.key < $1.key }.map { ($0.key, $0.value) }
    }

    private var trackList: some View {
        ScrollViewReader { proxy in
            List(
                selection: shownSelection(browser.location.trackID) {
                    browser.select(track: $0)
                }
            ) {
                if (browser.releaseGroup?.discCount ?? 1) > 1 {
                    ForEach(discs, id: \.disc) { disc in
                        Section {
                            rows(disc.rows)
                        } header: {
                            Text("Disc \(disc.disc)")
                                .sectionLabelStyle()
                                .tracking(0.44)
                                .padding(.top, 6)
                                .padding(.bottom, 4)
                                .padding(.leading, 2)
                                .accessibilityIdentifier("tracks.disc.\(disc.disc)")
                        }
                    }
                } else {
                    rows(browser.tracks)
                }
            }
            .columnList(rowHeight: RowHeight.track, focus: focus, equals: .tracks, moveLeft: moveLeft)
            // ⌥↩ on a link-only track offers Import: the import sheet with its link.
            .onKeyPress(.return, phases: .down) { press in
                guard press.modifiers == .option, let row = browser.selectedTrack, row.playState == .linkOnly,
                    let link = row.playability.link?.url, let window
                else { return .ignored }
                window.openImport(link: link)
                return .handled
            }
            .contextMenu(forSelectionType: String.self) { ids in
                if let row = ids.first.flatMap(row(id:)) {
                    Button("Edit…") { window?.present(WindowSheet(kind: .edit(.recording(row.recordingID)))) }
                    Button("Sources…") { sourcesRowID = row.id }
                    Divider()
                    AddToPlaylistMenu(item: .init(row: row))
                    Divider()
                    Button("Copy Link") { copyNoteLink(row.link) }
                    if let window, window.canShare {
                        Button("Copy Public Link") { Task { await window.copyPublicLink(.track, id: row.recordingID) } }
                    }
                }
            } primaryAction: { ids in
                if let row = ids.first.flatMap(row(id:)) {
                    browser.play(.track(row, in: browser.tracks, album: browser.releaseGroup))
                }
            }
            .onChange(of: browser.location.trackID) { _, id in
                if let id { proxy.scrollTo(id) }
            }
            .focusedValue(
                \.editSelection,
                browser.selectedTrack.map { row in
                    { window?.present(WindowSheet(kind: .edit(.recording(row.recordingID)))) }
                }
            )
            .accessibilityIdentifier("tracks.list")
        }
    }

    private func rows(_ rows: [TrackRow]) -> some View {
        ForEach(rows) { row in
            TrackRowView(
                row: row, emphasized: focus.wrappedValue == .tracks && row.id == browser.location.trackID,
                isPlaying: player.isPlaying(row),
                showsSources: Binding(
                    get: { sourcesRowID == row.id }, set: { sourcesRowID = $0 ? row.id : nil })
            )
            .columnRow()
            .softSelection(focus.wrappedValue != .tracks && row.id == browser.location.trackID)
            .itemProvider { TrackDrag(.init(row: row)).itemProvider }
        }
    }

    private func row(id: String) -> TrackRow? { browser.tracks.first { $0.id == id } }
}

private struct TrackRowView: View {
    let row: TrackRow
    let emphasized: Bool
    /// The now-playing bars replace the number.
    let isPlaying: Bool
    @Binding var showsSources: Bool

    @Environment(ServerConnection.self) private var connection
    @Environment(LibraryBrowser.self) private var browser

    var body: some View {
        let colors = RowForeground(emphasized: emphasized)
        TextRow(spacing: 0) {
            Button {
                showsSources = true
            } label: {
                PlayStateIcon(state: row.playState, emphasized: emphasized)
                    .frame(width: Metrics.trackIconColumn, height: RowHeight.track)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(String(localized: "\(row.playState.label) — click for sources"))
            .accessibilityLabel("Sources of \(row.title): \(row.playState.label)")
            .accessibilityIdentifier("tracks.row.\(row.id).sources")
            .popover(isPresented: $showsSources, arrowEdge: .trailing) {
                SourcesPopover(title: row.title, store: makeSources())
            }
            .centeredOnText()
            TrackMarkers(row: row, emphasized: emphasized)
            TextRow(spacing: 0) {
                Group {
                    if isPlaying {
                        Image(systemName: "chart.bar.fill")
                            .font(.system(size: 10))
                            .centeredOnText()
                            .accessibilityLabel("Now playing")
                            .accessibilityIdentifier("tracks.nowPlaying")
                    } else {
                        Text(row.number.map(String.init) ?? "")
                            .font(Typography.body)
                            .monospacedDigit()
                    }
                }
                .foregroundStyle(colors.tertiary)
                .frame(width: Metrics.trackNumberColumn - 6, alignment: .trailing)
                .padding(.trailing, 6)
                Text(row.title)
                    .font(Typography.body)
                    .italic(row.isItalic)
                    .foregroundStyle(row.isDimmed ? colors.tertiary : colors.primary)
                    .lineLimit(1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Group {
                    if let note = row.note {
                        Text(note.text)
                            .font(note.isCredit ? Typography.secondary : Typography.meta)
                            .foregroundStyle(
                                emphasized
                                    ? Palette.selText
                                    : note.isDanger ? Palette.danger : note.isCredit ? Palette.text2 : Palette.text3
                            )
                            .lineLimit(1)
                    } else {
                        Text(verbatim: " ").font(Typography.meta).accessibilityHidden(true)
                    }
                }
                .frame(width: Metrics.trackNoteColumn, alignment: .leading)
                .padding(.leading, 8)
                Text(Format.duration(ms: row.lengthMS) ?? "")
                    .font(Typography.meta)
                    .monospacedDigit()
                    .foregroundStyle(colors.tertiary)
                    .frame(width: Metrics.trackLengthColumn, alignment: .trailing)
            }
        }
        .padding(.horizontal, 6)
        .frame(height: RowHeight.track)
        .contentShape(Rectangle())
        .help(row.playState.label)
        .accessibilityElement(children: .combine)
        .accessibilityValue(isPlaying ? String(localized: "Now playing") : "")
        .accessibilityIdentifier("tracks.row.\(row.id)")
    }

    private func makeSources() -> SourcesStore {
        let store = SourcesStore(recordingID: row.recordingID, connection: connection)
        store.onChange = { [weak browser] in browser?.reload() }
        return store
    }
}

/// The markers beside the play state, each in a slot of its own so they line up down the
/// column: played on the radio, in a playlist, has a note.
private struct TrackMarkers: View {
    let row: TrackRow
    let emphasized: Bool

    var body: some View {
        HStack(spacing: 0) {
            slot(row.playedOnRadio) {
                marker("dot.radiowaves.left.and.right", label: String(localized: "Played on the radio"))
            }
            slot(row.inPlaylist) { marker("music.note.list", label: String(localized: "In a playlist")) }
            slot(row.hasNote) { NoteIndicator(emphasized: emphasized) }
        }
        .centeredOnText()
    }

    @ViewBuilder private func slot(_ shown: Bool, @ViewBuilder _ content: () -> some View) -> some View {
        Group {
            if shown { content() } else { Color.clear.accessibilityHidden(true) }
        }
        .frame(width: Metrics.trackMarkerSlot, height: Metrics.playStateIcon)
    }

    private func marker(_ symbol: String, label: String) -> some View {
        Image(systemName: symbol)
            .font(Typography.glyphMeta)
            .foregroundStyle(RowForeground(emphasized: emphasized).tertiary)
            .help(label)
            .accessibilityLabel(label)
    }
}

/// "None of these 8 tracks play here. 6 have a Spotify link." with Import…
private struct NoPlayableBanner: View {
    let text: String
    let importLink: () -> Void

    static func text(for group: Components.Schemas.ReleaseGroupDetail) -> String? {
        let states = group.playStates
        guard group.trackCount > 0, states.file + states.slice + states.radioExcerpt == 0 else { return nil }
        let total =
            group.trackCount == 1
            ? String(localized: "This track does not play here.")
            : String(localized: "None of these \(Format.count(group.trackCount)) tracks play here.")
        let links = states.linkOnly
        guard links > 0 else { return total }
        let kind =
            group.linkKinds.count == 1
            ? String(localized: "a \(group.linkKinds[0].displayName) link") : String(localized: "a link")
        let have =
            links == 1
            ? String(localized: "1 has \(kind).")
            : String(localized: "\(Format.count(links)) have \(kind).")
        return "\(total) \(have)"
    }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "link")
                .font(Typography.glyph)
                .foregroundStyle(Palette.text2)
                .accessibilityHidden(true)
            Text(text)
                .font(Typography.secondary)
                .foregroundStyle(Palette.text)
                .lineLimit(2)
            Spacer(minLength: 0)
            Button("Import…", action: importLink)
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .accessibilityIdentifier("tracks.banner.import")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(Palette.chip)
        .overlay(alignment: .bottom) { HairlineDivider() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("tracks.banner")
    }
}
