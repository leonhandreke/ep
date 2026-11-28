import EPAPI
import SwiftUI

/// The Radio view's three list columns (§6): shows, the show's episodes, the episode's
/// tracklist. Keyboard as in the Library: ← and → move between the columns; moving right
/// into a column with nothing selected selects its first row; Return plays from the
/// selected episode track.
struct RadioColumns: View {
    @Environment(RadioBrowser.self) private var radio
    @FocusState private var focus: RadioColumn?

    var body: some View {
        ColumnGrid(spec: .radio) {
            ListColumn(id: "shows", label: "Shows", background: Palette.side) {
                ShowsColumn(focus: $focus) { moveRight(from: .shows) }
            }
            ListColumn(id: "episodes", label: "Episodes") {
                EpisodesColumn(focus: $focus, moveLeft: { focus = .shows }) { moveRight(from: .episodes) }
            }
            ListColumn(id: "tracklist", label: "Tracklist", trailingBorder: false) {
                TracklistColumn(focus: $focus) { focus = .episodes }
            }
        }
    }

    private func moveRight(from column: RadioColumn) {
        switch column {
        case .shows:
            guard radio.location.showID != nil, let first = radio.episodes.first else { return }
            if radio.location.episodeID == nil { radio.select(episode: first.id) }
            focus = .episodes
        case .episodes:
            guard radio.location.episodeID != nil, let first = radio.tracks.first else { return }
            if radio.location.trackID == nil { radio.select(track: first.id) }
            focus = .tracklist
        case .tracklist:
            break
        }
    }
}

enum RadioColumn: Hashable {
    case shows, episodes, tracklist
}

// MARK: - Shows

/// "SHOWS · 14", then 40 pt rows: round 28 pt image, name over station. No filter field.
private struct ShowsColumn: View {
    var focus: FocusState<RadioColumn?>.Binding
    let moveRight: () -> Void

    @Environment(RadioBrowser.self) private var radio

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Shows · \(radio.shows.count)")
                .sectionLabelStyle()
                .padding(.horizontal, 14)
                .padding(.top, 10)
                .padding(.bottom, 4)
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier("shows.header")
            if radio.shows.isEmpty {
                switch radio.showsPhase {
                case .failed(let message): ColumnMessage(id: "shows", text: message) { radio.reload() }
                case .loaded: ColumnMessage(id: "shows", text: String(localized: "No radio shows yet."))
                case .idle: ConnectionStatusText()
                case .loading: DelayedSkeleton(rowHeight: RowHeight.show, cover: true)
                }
            } else {
                list
            }
        }
    }

    private var list: some View {
        ScrollViewReader { proxy in
            List(
                selection: shownSelection(radio.location.showID) {
                    radio.select(show: $0)
                }
            ) {
                ForEach(radio.shows, id: \.id) { show in
                    ShowRow(show: show, emphasized: focus.wrappedValue == .shows && show.id == radio.location.showID)
                        .tag(show.id)
                        .softSelection(
                            focus.wrappedValue != .shows && show.id == radio.location.showID, radius: Radius.rowLarge)
                        .listRowInsets(EdgeInsets(top: 0, leading: 6, bottom: 0, trailing: 6))
                        .listRowSeparator(.hidden)
                }
            }
            .listStyle(.inset)
            .scrollContentBackground(.hidden)
            .environment(\.defaultMinListRowHeight, RowHeight.show)
            .focused(focus, equals: .shows)
            .onKeyPress(.rightArrow) {
                moveRight()
                return .handled
            }
            .contextMenu(forSelectionType: String.self) { ids in
                if let show = ids.first.flatMap({ id in radio.shows.first { $0.id == id } }) {
                    Button("Copy Link") { copyNoteLink(show.link) }
                }
            }
            .onChange(of: radio.location.showID) { _, id in
                if let id { proxy.scrollTo(id) }
            }
            .accessibilityIdentifier("shows.list")
        }
    }
}

private struct ShowRow: View {
    let show: Components.Schemas.RadioShowRead
    let emphasized: Bool

    var body: some View {
        let colors = RowForeground(emphasized: emphasized)
        HStack(spacing: 8) {
            CoverThumbnail(path: show.imageUrl, size: 28, radius: 14)
            VStack(alignment: .leading, spacing: 1) {
                Text(show.name).font(Typography.rowTitle).foregroundStyle(colors.primary)
                Text(show.station.displayName).font(Typography.meta).foregroundStyle(colors.tertiary)
            }
            .lineLimit(1)
            Spacer(minLength: 0)
        }
        .frame(height: RowHeight.show)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("shows.row.\(show.id)")
    }
}

// MARK: - Episodes

/// Header "Late Night Tapes" / "NTS · 46 episodes"; 48 pt rows: 36 pt cover, title over
/// "14 Mar 2025 · London".
private struct EpisodesColumn: View {
    var focus: FocusState<RadioColumn?>.Binding
    let moveLeft: () -> Void
    let moveRight: () -> Void

    @Environment(RadioBrowser.self) private var radio

    var body: some View {
        VStack(spacing: 0) {
            ColumnHeader(id: "episodes", title: radio.show?.name, meta: meta)
            content
        }
    }

    private var meta: String? {
        guard let show = radio.show else { return nil }
        let count =
            show.episodeCount == 1
            ? String(localized: "1 episode") : String(localized: "\(LibraryFormat.count(show.episodeCount)) episodes")
        return "\(show.station.displayName) · \(count)"
    }

    @ViewBuilder private var content: some View {
        if radio.location.showID == nil {
            Color.clear
        } else if radio.episodes.isEmpty {
            switch radio.episodesPhase {
            case .failed(let message): ColumnMessage(id: "episodes", text: message) { radio.reload() }
            case .loaded: ColumnMessage(id: "episodes", text: String(localized: "No episodes."))
            case .loading, .idle: DelayedSkeleton(rowHeight: RowHeight.episode, cover: true)
            }
        } else {
            list
        }
    }

    private var list: some View {
        ScrollViewReader { proxy in
            List(
                selection: shownSelection(radio.location.episodeID) {
                    radio.select(episode: $0)
                }
            ) {
                ForEach(radio.episodes, id: \.id) { episode in
                    EpisodeRow(
                        episode: episode,
                        emphasized: focus.wrappedValue == .episodes && episode.id == radio.location.episodeID
                    )
                    .tag(episode.id)
                    .softSelection(
                        focus.wrappedValue != .episodes && episode.id == radio.location.episodeID,
                        radius: Radius.rowLarge)
                    .listRowInsets(EdgeInsets(top: 0, leading: 6, bottom: 0, trailing: 6))
                    .listRowSeparator(.hidden)
                }
            }
            .listStyle(.inset)
            .scrollContentBackground(.hidden)
            .environment(\.defaultMinListRowHeight, RowHeight.episode)
            .focused(focus, equals: .episodes)
            .onKeyPress(.leftArrow) {
                moveLeft()
                return .handled
            }
            .onKeyPress(.rightArrow) {
                moveRight()
                return .handled
            }
            .contextMenu(forSelectionType: String.self) { ids in
                if let episode = ids.first.flatMap({ id in radio.episodes.first { $0.id == id } }) {
                    Button("Play Episode") {
                        radio.select(episode: episode.id)
                        Task {
                            await radio.settle()
                            radio.play(from: nil)
                        }
                    }
                    Button("Copy Link") { copyNoteLink(episode.link) }
                }
            } primaryAction: { ids in
                guard let id = ids.first else { return }
                radio.select(episode: id)
                Task {
                    await radio.settle()
                    radio.play(from: nil)
                }
            }
            .onChange(of: radio.location.episodeID) { _, id in
                if let id { proxy.scrollTo(id) }
            }
            .accessibilityIdentifier("episodes.list")
        }
    }
}

private struct EpisodeRow: View {
    let episode: Components.Schemas.RadioEpisodeRead
    let emphasized: Bool

    var body: some View {
        let colors = RowForeground(emphasized: emphasized)
        HStack(spacing: 10) {
            CoverThumbnail(path: episode.imageUrl, size: 36, radius: Radius.cover)
            VStack(alignment: .leading, spacing: 2) {
                Text(episode.name).font(Typography.rowTitle).foregroundStyle(colors.primary)
                Text(RadioFormat.episodeMeta(episode)).font(Typography.meta).foregroundStyle(colors.tertiary)
            }
            .lineLimit(1)
            Spacer(minLength: 0)
        }
        .frame(height: RowHeight.episode)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("episodes.row.\(episode.id)")
    }
}

// MARK: - Tracklist

/// Header "14 Mar 2025 — Homage to the night shift" / "31 tracks · 2:00:00 · 22 matched";
/// 26 pt rows on the grid `64 1fr 1.3fr 120`: time, artist, title, state. Matched tracks'
/// artist and title have a link icon each that shows them in the Library. Double-click or Return plays the episode
/// from the track; the track playing now shows the bars.
private struct TracklistColumn: View {
    var focus: FocusState<RadioColumn?>.Binding
    let moveLeft: () -> Void

    @Environment(RadioBrowser.self) private var radio
    @Environment(Player.self) private var player
    @State private var repointing: RepointRequest?

    var body: some View {
        VStack(spacing: 0) {
            ColumnHeader(id: "tracklist", title: title, meta: radio.episode.map(RadioFormat.tracklistMeta))
            if let error = radio.trackError {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 4)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .accessibilityIdentifier("tracklist.error")
            }
            content
        }
        .sheet(item: $repointing) { request in
            RepointSheet(track: request.track) { recordingID in
                radio.repoint(track: request.id, to: recordingID)
            }
        }
    }

    private var title: String? {
        guard let episode = radio.episode, episode.id == radio.location.episodeID else { return nil }
        return [RadioFormat.day(episode.broadcastAt), episode.name].compactMap(\.self).joined(separator: " — ")
    }

    @ViewBuilder private var content: some View {
        if radio.location.episodeID == nil {
            Color.clear
        } else if let episode = radio.episode, episode.id == radio.location.episodeID {
            if episode.tracks.isEmpty {
                ColumnMessage(id: "tracklist", text: String(localized: "No tracklist."))
            } else {
                list(episode)
            }
        } else {
            switch radio.episodePhase {
            case .failed(let message): ColumnMessage(id: "tracklist", text: message) { radio.reload() }
            default: DelayedSkeleton(rowHeight: RowHeight.episodeTrack)
            }
        }
    }

    /// The track of this episode playing now.
    private func playingTrackID(_ episode: Components.Schemas.RadioEpisodeDetail) -> String? {
        guard case .episode(let playing) = player.current?.kind, playing.id == episode.id else { return nil }
        return player.currentEntry?.id
    }

    private func list(_ episode: Components.Schemas.RadioEpisodeDetail) -> some View {
        let playing = playingTrackID(episode)
        return ScrollViewReader { proxy in
            List(
                selection: shownSelection(radio.location.trackID) {
                    radio.select(track: $0)
                }
            ) {
                ForEach(episode.tracks, id: \.id) { track in
                    TracklistRow(
                        track: track, emphasized: focus.wrappedValue == .tracklist && track.id == radio.location.trackID,
                        isPlaying: track.id == playing
                    )
                    .tag(track.id)
                    .softSelection(focus.wrappedValue != .tracklist && track.id == radio.location.trackID)
                    .listRowInsets(EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: 0))
                    .listRowSeparator(.hidden)
                }
            }
            .listStyle(.inset)
            .scrollContentBackground(.hidden)
            .environment(\.defaultMinListRowHeight, RowHeight.episodeTrack)
            .focused(focus, equals: .tracklist)
            .onKeyPress(.leftArrow) {
                moveLeft()
                return .handled
            }
            .contextMenu(forSelectionType: String.self) { ids in
                if let track = ids.first.flatMap({ id in episode.tracks.first { $0.id == id } }) {
                    menu(for: track)
                }
            } primaryAction: { ids in
                if let id = ids.first { radio.play(from: id) }
            }
            .onChange(of: radio.location.trackID) { _, id in
                if let id { proxy.scrollTo(id) }
            }
            .accessibilityIdentifier("tracklist.list")
        }
    }

    @ViewBuilder private func menu(for track: Components.Schemas.RadioEpisodeTrackRead) -> some View {
        Button("Play from Here") { radio.play(from: track.id) }
            .disabled(track.startMs == nil || radio.episode?.playback == nil)
        // Only a track with a time range: its part of the episode is what plays.
        if track.playback != nil {
            AddToPlaylistMenu(item: .init(episodeTrack: track.id))
        }
        Divider()
        Button(track.recording == nil ? "Match to Recording…" : "Match to Another Recording…") {
            repointing = RepointRequest(track: track)
        }
        if track.recording != nil {
            Button("Unmatch") { radio.repoint(track: track.id, to: nil) }
        }
        if let recording = track.recording {
            Divider()
            Button("Copy Link") { copyNoteLink(recording.link) }
        }
    }
}

/// The episode track whose recording is being chosen (the re-point sheet).
private struct RepointRequest: Identifiable {
    let track: Components.Schemas.RadioEpisodeTrackRead
    var id: String { track.id }
}

private struct TracklistRow: View {
    let track: Components.Schemas.RadioEpisodeTrackRead
    let emphasized: Bool
    let isPlaying: Bool

    @Environment(WindowModel.self) private var window: WindowModel?

    /// Artist and title share the row as `minmax(0, 1fr) minmax(0, 1.3fr)`, 8 apart.
    private static let textColumns = ColumnSpec(fractions: [1, 1.3], minimums: [0, 0], gap: 8)

    var body: some View {
        let colors = RowForeground(emphasized: emphasized)
        let recording = track.recording
        TextRow(spacing: 8) {
            TextRow(spacing: 4) {
                if isPlaying {
                    Image(systemName: "chart.bar.fill")
                        .font(.system(size: 9))
                        .centeredOnText()
                        .accessibilityHidden(true)
                }
                Text(RadioFormat.time(track))
                    .italic(track.offsetIsEstimate)
                    .monospacedDigit()
            }
            .font(Typography.body)
            .foregroundStyle(colors.tertiary)
            .frame(width: 64, alignment: .leading)
            ColumnGrid(spec: Self.textColumns) {
                cell(
                    recording?.artistCredit.name ?? track.artistText,
                    to: recording?.artistCredit.names.first.map { EntityRef(type: .artist, id: $0.artistId) },
                    colors: colors, id: "tracklist.row.\(track.id).artist", label: String(localized: "Show artist")
                )
                cell(
                    recording?.title ?? track.titleText,
                    to: recording.map { EntityRef(type: .recording, id: $0.id) }, colors: colors,
                    id: "tracklist.row.\(track.id).title", label: String(localized: "Show track")
                )
            }
            Text(RadioFormat.state(track))
                .font(Typography.meta)
                .foregroundStyle(
                    emphasized ? Palette.selText : track.state == .excerptOnly ? Palette.warn : Palette.text3
                )
                .lineLimit(1)
                .frame(width: 120, alignment: .trailing)
        }
        .padding(.horizontal, 6)
        .frame(height: RowHeight.episodeTrack)
        .contentShape(Rectangle())
        .help(RadioFormat.help(track))
        .accessibilityElement(children: .combine)
        .accessibilityValue(isPlaying ? String(localized: "Now playing") : "")
        // The links are folded into the row: VoiceOver reaches them as actions.
        .accessibilityActions {
            if let artist = recording?.artistCredit.names.first {
                Button("Show Artist") { open(EntityRef(type: .artist, id: artist.artistId)) }
            }
            if let recording {
                Button("Show Track") { open(EntityRef(type: .recording, id: recording.id)) }
            }
        }
        .accessibilityIdentifier("tracklist.row.\(track.id)")
    }

    private func open(_ ref: EntityRef) {
        window?.open(OpenTarget(entity: ref), newWindow: false)
    }

    /// An episode track's artist or title, as text; a matched one is followed by a small link icon
    /// that shows it in the Library (⌥⌘-click: in a new window). Unmatched text is `--text2`.
    private func cell(_ text: String, to ref: EntityRef?, colors: RowForeground, id: String, label: String)
        -> some View
    {
        TextRow(spacing: 4) {
            Text(text)
                .font(Typography.body)
                .foregroundStyle(ref == nil ? colors.secondary : colors.primary)
                .lineLimit(1)
            if let ref {
                Button {
                    window?.open(
                        OpenTarget(entity: ref), newWindow: NSEvent.modifierFlags.contains([.command, .option]))
                } label: {
                    Image(systemName: "link")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(emphasized ? Palette.selText : Palette.accent)
                        .frame(width: 16, height: 16)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .pointerStyle(.link)
                .help(label)
                .accessibilityLabel("\(label): \(text)")
                .accessibilityIdentifier(id)
                .centeredOnText()
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
