import EPAPI
import SwiftUI

/// Review matches: radio entries whose MusicBrainz lookup did not take a recording without
/// asking, on the left; the selected one on the right with what the station wrote, a play
/// button for its slice of the episode and its candidates side by side (title, artist,
/// album, year, length, why it was not taken). Accept (↩), none of these (⌫), or search
/// MusicBrainz for more (/). Driven by the keyboard like the import review
/// (`MatchReviewModel`).
struct MatchReviewSheet: View {
    @Environment(ServerConnection.self) private var connection
    @Environment(ImportStore.self) private var imports
    @Environment(Player.self) private var player
    @Environment(\.dismiss) private var dismiss
    @State private var model: MatchReviewModel?
    @State private var preview = ReviewPreview()
    @State private var searching = false
    @State private var query = ""
    @FocusState private var keyboardFocus: Bool
    @FocusState private var searchFocus: Bool

    var body: some View {
        VStack(spacing: 0) {
            if let model {
                switch model.phase {
                case .loading:
                    ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
                case .failed(let message):
                    ColumnMessage(id: "matchReview.message", text: message).frame(maxHeight: .infinity)
                case .ready:
                    header(model)
                    HairlineDivider()
                    HStack(spacing: 0) {
                        entryList(model)
                            .frame(width: 360)
                            .background(Palette.side)
                        HairlineDivider(axis: .vertical)
                        if let entry = model.selected {
                            detail(model, entry)
                        } else {
                            Text("Nothing to review.")
                                .foregroundStyle(Palette.text3)
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                                .accessibilityIdentifier("matchReview.empty")
                        }
                    }
                }
            }
            footer
        }
        .frame(width: 1040, height: 700)
        .background(Palette.bg)
        .focusable()
        .focusEffectDisabled()
        .focused($keyboardFocus)
        .onKeyPress(phases: .down) { press in handle(press) }
        .onChange(of: model?.selectedID) {
            preview.stop()
            closeSearch()
        }
        .task {
            guard model == nil else { return }
            let model = MatchReviewModel(connection: connection)
            model.onDecision = { [imports] action in
                imports.refresh()
                if action == .accept { imports.libraryDidChange() }
            }
            self.model = model
            await model.load()
            keyboardFocus = true
        }
        .onDisappear { preview.stop() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("matchReview.sheet")
    }

    // MARK: - Keys

    private func handle(_ press: KeyPress) -> KeyPress.Result {
        guard let model, model.phase == .ready, !searching else { return .ignored }
        guard press.modifiers.isDisjoint(with: [.command, .option, .control]) else { return .ignored }
        switch press.key {
        case .upArrow: model.move(-1)
        case .downArrow: model.move(1)
        case .return: Task { await model.accept() }
        case .delete, .deleteForward: Task { await model.reject() }
        case .space:
            guard let entry = model.selected, entry.playback != nil else { return .ignored }
            togglePreview(entry)
        default:
            if press.characters == "/", model.selected != nil {
                openSearch()
                return .handled
            }
            return model.press(press.characters) ? .handled : .ignored
        }
        return .handled
    }

    /// Space: the entry's slice of the episode plays, or stops. The app's player pauses
    /// meanwhile.
    private func togglePreview(_ entry: MatchReviewModel.Entry) {
        guard let playback = entry.playback, let url = connection.url(playback.streamUrl) else { return }
        if player.isPlaying { player.pause() }
        let slice = ReviewModel.Preview(
            streamPath: playback.streamUrl, mediaType: playback.mediaType, startMS: playback.startMs,
            endMS: playback.endMs)
        preview.toggle(slice, rowID: entry.episodeTrackId, url: url)
    }

    private func openSearch() {
        query = model?.selected.map { "\($0.artistText) \($0.titleText)" } ?? ""
        searching = true
        searchFocus = true
    }

    private func closeSearch() {
        guard searching else { return }
        searching = false
        keyboardFocus = true
    }

    // MARK: - Parts

    private func header(_ model: MatchReviewModel) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Review matches")
                    .font(Typography.reviewTitle)
                    .accessibilityIdentifier("matchReview.title")
                Text(
                    model.total == 1
                        ? "1 radio entry MusicBrainz was not sure about"
                        : "\(model.total) radio entries MusicBrainz was not sure about"
                )
                .font(Typography.secondary)
                .foregroundStyle(Palette.text2)
                .accessibilityIdentifier("matchReview.headline")
            }
            Spacer(minLength: 12)
            Toggle("Also add the album", isOn: Binding(get: { model.addAlbum }, set: { model.addAlbum = $0 }))
                .toggleStyle(.checkbox)
                .help("Accepting also adds the album the recording is on, as an automatic match does (A)")
                .accessibilityIdentifier("matchReview.addAlbum")
        }
        .padding(.horizontal, 20)
        .frame(height: 64)
    }

    private func entryList(_ model: MatchReviewModel) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(model.entries, id: \.episodeTrackId) { entry in
                        EntryRow(entry: entry, selected: entry.episodeTrackId == model.selectedID)
                            .id(entry.episodeTrackId)
                            .onTapGesture { model.select(entry.episodeTrackId) }
                    }
                }
                .padding(8)
            }
            .onChange(of: model.selectedID) { _, id in
                guard let id else { return }
                withAnimation(.easeOut(duration: 0.12)) { proxy.scrollTo(id) }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Entries")
        .accessibilityIdentifier("matchReview.entries")
    }

    private func detail(_ model: MatchReviewModel, _ entry: MatchReviewModel.Entry) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(spacing: 10) {
                    Text(entry.episodeLine.uppercased()).sectionLabelStyle().lineLimit(1)
                        .accessibilityIdentifier("matchReview.eyebrow")
                    if entry.playback != nil {
                        let playing = preview.rowID == entry.episodeTrackId
                        Button {
                            togglePreview(entry)
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: playing ? "stop.fill" : "play.fill").font(Typography.glyphPlaying)
                                Text(playing ? "Stop" : "Play \(entry.time ?? "")")
                                KeyCap("space")
                            }
                        }
                        .buttonStyle(SmallBorderedButtonStyle())
                        .accessibilityLabel(playing ? "Stop" : "Play the entry")
                        .accessibilityIdentifier("matchReview.play")
                    }
                }
                Text(entry.displayTitle)
                    .font(Typography.question)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                    .accessibilityIdentifier("matchReview.question")
                if !entry.musicbrainzLookupDetail.isEmpty {
                    Text(entry.musicbrainzLookupDetail)
                        .font(Typography.secondary)
                        .foregroundStyle(Palette.text2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
                VStack(alignment: .leading, spacing: 6) {
                    let choice = model.choice(for: entry)
                    ForEach(Array(entry.candidates.enumerated()), id: \.element.id) { index, candidate in
                        CandidateView(
                            candidate: candidate, key: index < 9 ? String(index + 1) : nil,
                            chosen: candidate.id == choice?.id
                        ) { model.choose(candidate, in: entry) }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Candidates")
                .accessibilityIdentifier("matchReview.candidates")
                actions(model)
                if searching {
                    searchField(model)
                } else {
                    Button {
                        openSearch()
                    } label: {
                        HStack(spacing: 6) {
                            Text("Search MusicBrainz for another…")
                            KeyCap("/")
                        }
                    }
                    .accessibilityIdentifier("matchReview.search")
                }
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("matchReview.detail")
    }

    private func actions(_ model: MatchReviewModel) -> some View {
        HStack(spacing: 8) {
            Button {
                Task { await model.accept() }
            } label: {
                HStack(spacing: 6) {
                    Text(model.addAlbum ? "Accept with its album" : "Accept the recording only")
                    KeyCap("↩")
                }
            }
            .buttonStyle(.borderedProminent)
            .disabled(model.isSubmitting || model.selected?.candidates.isEmpty != false)
            .accessibilityIdentifier("matchReview.accept")
            Button {
                Task { await model.reject() }
            } label: {
                HStack(spacing: 6) {
                    Text("None of these")
                    KeyCap("⌫")
                }
            }
            .disabled(model.isSubmitting)
            .accessibilityIdentifier("matchReview.reject")
            if model.isSubmitting { ProgressView().controlSize(.small) }
        }
    }

    private func searchField(_ model: MatchReviewModel) -> some View {
        HStack(spacing: 8) {
            TextField("Artist and title", text: $query)
                .textFieldStyle(.roundedBorder)
                .focused($searchFocus)
                .onSubmit {
                    Task {
                        await model.search(query)
                        closeSearch()
                    }
                }
                .onExitCommand { closeSearch() }
                .accessibilityIdentifier("matchReview.search.field")
            Button("Search") {
                Task {
                    await model.search(query)
                    closeSearch()
                }
            }
            .disabled(query.trimmingCharacters(in: .whitespaces).isEmpty || model.isSubmitting)
            .accessibilityIdentifier("matchReview.search.run")
        }
    }

    private var footer: some View {
        HStack(spacing: 14) {
            Group {
                Text("↑ ↓ entry")
                Text("1–9 candidate")
                Text("↩ accept")
                Text("⌫ none of these")
                Text("A album")
                Text("/ search")
                Text("space play")
            }
            .font(Typography.secondary)
            .foregroundStyle(Palette.text2)
            if let message = preview.message {
                Text(message)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .lineLimit(1)
            }
            if let error = model?.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .lineLimit(2)
                    .accessibilityIdentifier("matchReview.error")
            }
            Spacer(minLength: 8)
            Button("Done") { dismiss() }
                // Escape closes the search first, not the sheet.
                .keyboardShortcut(searching ? nil : .cancelAction)
                .accessibilityIdentifier("matchReview.done")
        }
        .padding(.horizontal, 20)
        .frame(height: 56)
        .background(Palette.side)
        .overlay(alignment: .top) { HairlineDivider() }
    }
}

/// An entry in the left pane: its time in the episode, "Artist — Title" as the station
/// wrote it, the show and episode, and how many candidates it has.
private struct EntryRow: View {
    let entry: MatchReviewModel.Entry
    let selected: Bool

    var body: some View {
        TextRow(spacing: 8) {
            Text(entry.time ?? "")
                .font(Typography.body.monospacedDigit())
                .italic(entry.offsetIsEstimate)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .frame(width: 62, alignment: .leading)
            VStack(alignment: .leading, spacing: 3) {
                Text(entry.displayTitle).font(Typography.name).lineLimit(1)
                Text(entry.episodeLine).font(Typography.secondary).lineLimit(1)
                    .foregroundStyle(selected ? Palette.selText.opacity(0.9) : Palette.text2)
                Text(entry.candidates.count == 1 ? "1 candidate" : "\(entry.candidates.count) candidates")
                    .font(Typography.secondary)
                    .foregroundStyle(selected ? Palette.selText.opacity(0.9) : Palette.text3)
            }
            Spacer(minLength: 0)
        }
        .foregroundStyle(selected ? Palette.selText : Palette.text)
        .padding(.horizontal, 10)
        .padding(.vertical, 9)
        .background(selected ? Palette.sel : .clear, in: RoundedRectangle(cornerRadius: Radius.largeButton))
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
        .accessibilityIdentifier("matchReview.row.\(entry.episodeTrackId)")
    }
}

/// A candidate (as the import review's options: padding 10 12, radius 8, 1 pt border;
/// chosen: 2 pt `--sel` border on `--selsoft`): title and artist with its fit, the album,
/// and its length, why it was not taken and how it was found; its key cap.
private struct CandidateView: View {
    let candidate: MatchReviewModel.Candidate
    let key: String?
    let chosen: Bool
    let choose: () -> Void

    var body: some View {
        Button(action: choose) {
            TextRow(spacing: 8) {
                Image(systemName: chosen ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(chosen ? Palette.sel : Palette.text3)
                    .centeredOnText()
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 4) {
                        Text(candidate.displayTitle).font(chosen ? Typography.name : Typography.body)
                        if let score = candidate.score {
                            Text("· fits \(ImportFormat.score(score))")
                                .font(Typography.body.monospacedDigit())
                                .foregroundStyle(Palette.text2)
                        }
                    }
                    if let release = candidate.releaseLine {
                        Text(release).font(Typography.secondary).foregroundStyle(Palette.text2)
                    }
                    Text(candidate.detailLine).font(Typography.secondary).foregroundStyle(Palette.text3)
                }
                Spacer(minLength: 8)
                if let key { KeyCap(key).centeredOnText() }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
            .background(chosen ? Palette.selSoft : .clear, in: RoundedRectangle(cornerRadius: Radius.largeButton))
            .overlay(
                RoundedRectangle(cornerRadius: Radius.largeButton)
                    .strokeBorder(chosen ? Palette.sel : Palette.line, lineWidth: chosen ? 2 : 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(
            [candidate.displayTitle, candidate.releaseLine, candidate.detailLine].compactMap { $0 }
                .joined(separator: ", ")
        )
        .accessibilityAddTraits(chosen ? [.isSelected] : [])
        .accessibilityHint(key.map { "Key \($0)" } ?? "")
        .accessibilityIdentifier("matchReview.candidate.\(candidate.id)")
    }
}
