import EPAPI
import SwiftUI

/// Review uncertain matches: questions on the left, the selected
/// one on the right with the incoming item next to the candidate and its options as a
/// radio group. Driven by the keyboard (`ReviewModel`); defaults are preselected, so
/// Confirm all (⌘↩) is enough when they are right.
struct ReviewSheet: View {
    let jobID: String
    /// After Confirm: the job runs again.
    let confirmed: (Components.Schemas.ImportJobRead) -> Void
    /// After Confirm or Later, where the review was opened from (the import sheet, which
    /// replaces this one); without it the sheet closes.
    var back: (() -> Void)?

    @Environment(ServerConnection.self) private var connection
    @Environment(Player.self) private var player
    @Environment(\.dismiss) private var dismiss
    @State private var model: ReviewModel?
    @State private var preview = ReviewPreview()
    @State private var searching = false
    @FocusState private var keyboardFocus: Bool

    var body: some View {
        VStack(spacing: 0) {
            if let model {
                switch model.phase {
                case .loading:
                    ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
                case .failed(let message):
                    ColumnMessage(id: "review.message", text: message).frame(maxHeight: .infinity)
                case .ready:
                    header(model)
                    HairlineDivider()
                    HStack(spacing: 0) {
                        QuestionList(model: model)
                            .frame(width: 400)
                            .background(Palette.side)
                        HairlineDivider(axis: .vertical)
                        if let row = model.selected {
                            QuestionDetail(
                                model: model, row: row, searching: $searching, keyboardFocus: $keyboardFocus,
                                preview: preview, togglePreview: { togglePreview(row) })
                        } else {
                            Text("Nothing to review.").foregroundStyle(Palette.text3)
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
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
        // Another question (a click, ↑↓ is the field's own while it is open): the search
        // belongs to the one it was opened for, and the keys come back to the sheet.
        .onChange(of: model?.selectedID) {
            preview.stop()
            if searching {
                searching = false
                keyboardFocus = true
            }
        }
        .task {
            guard model == nil else { return }
            let model = ReviewModel(jobID: jobID, connection: connection)
            self.model = model
            await model.load()
            keyboardFocus = true
        }
        .onDisappear { preview.stop() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("review.sheet")
    }

    /// Space: the selected question's incoming track plays, or stops. The app's player
    /// pauses meanwhile.
    private func togglePreview(_ row: ReviewModel.Row) {
        guard let source = row.preview, let url = connection.url(source.streamPath) else { return }
        if player.isPlaying { player.pause() }
        preview.toggle(source, rowID: row.id, url: url)
    }

    private func handle(_ press: KeyPress) -> KeyPress.Result {
        guard let model, model.phase == .ready, !searching else { return .ignored }
        guard press.modifiers.isDisjoint(with: [.command, .option, .control]) else { return .ignored }
        switch press.key {
        case .upArrow: model.move(-1)
        case .downArrow: model.move(1)
        case .return: model.acceptAndNext()
        case .space:
            guard let row = model.selected, row.preview != nil else { return .ignored }
            togglePreview(row)
        default:
            if press.characters == "/", model.searchType != nil {
                searching = true
                return .handled
            }
            return model.press(press.characters) ? .handled : .ignored
        }
        return .handled
    }

    private func header(_ model: ReviewModel) -> some View {
        HStack(spacing: 12) {
            CoverThumbnail(path: model.job?.coverUrl, size: 36, radius: 18)
            VStack(alignment: .leading, spacing: 2) {
                Text("Review import — \(model.job.map { ImportStore.Job($0).displayTitle } ?? "")")
                    .font(Typography.reviewTitle)
                    .lineLimit(1)
                    .accessibilityIdentifier("review.title")
                let headline = model.headline
                Group {
                    if let decisions = headline.decisions {
                        Text("\(headline.items) · \(Text(decisions).bold().foregroundStyle(Palette.warn))")
                    } else {
                        Text(headline.items)
                    }
                }
                .font(Typography.secondary)
                .foregroundStyle(Palette.text2)
                .accessibilityIdentifier("review.headline")
            }
            Spacer(minLength: 12)
            Picker(
                "Show",
                selection: Binding(get: { model.filter }, set: { model.filter = $0 })
            ) {
                Text("Uncertain \(model.openCount)").tag(ReviewModel.Filter.uncertain)
                Text("All \(model.rows.count)").tag(ReviewModel.Filter.all)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
            .accessibilityLabel("Show uncertain or all questions")
            .accessibilityIdentifier("review.filter")
        }
        .padding(.horizontal, 20)
        .frame(height: 64)
    }

    private var footer: some View {
        HStack(spacing: 14) {
            Group {
                Text("↑ ↓ question")
                Text("1–9 candidate")
                Text("↩ accept & next")
                Text("/ search library")
                // Only where the job's files are there to preview.
                if model?.rows.contains(where: { $0.preview != nil }) == true {
                    Text("space preview audio")
                }
            }
            .font(Typography.secondary)
            .foregroundStyle(Palette.text2)
            if let message = preview.message {
                Text(message)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .lineLimit(1)
                    .accessibilityIdentifier("review.previewError")
            }
            if let error = model?.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .lineLimit(2)
                    .accessibilityIdentifier("review.error")
            }
            Spacer(minLength: 8)
            if model?.isSubmitting == true { ProgressView().controlSize(.small) }
            Button("Later", action: leave)
                // Escape closes the library search first, not the sheet.
                .keyboardShortcut(searching ? nil : .cancelAction)
                .accessibilityIdentifier("review.later")
            Button(confirmTitle, action: confirm)
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(model?.canConfirm != true)
                .accessibilityIdentifier("review.confirm")
        }
        .padding(.horizontal, 20)
        .frame(height: 56)
        .background(Palette.side)
        .overlay(alignment: .top) { HairlineDivider() }
    }

    private var confirmTitle: String {
        let count = model?.answers.count ?? 0
        return count > 0 ? String(localized: "Confirm \(count) ⌘↩") : String(localized: "Confirm ⌘↩")
    }

    private func confirm() {
        guard let model else { return }
        Task {
            guard let job = await model.confirm() else { return }
            confirmed(job)
            leave()
        }
    }

    private func leave() {
        if let back { back() } else { dismiss() }
    }
}
