import AppKit
import EPAPI
import SwiftUI

/// The right pane: eyebrow, question, the comparison, the options, and "Search the
/// library for another…".
struct QuestionDetail: View {
    let model: ReviewModel
    let row: ReviewModel.Row
    @Binding var searching: Bool
    var keyboardFocus: FocusState<Bool>.Binding
    let preview: ReviewPreview
    let togglePreview: () -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(spacing: 10) {
                    Text(row.eyebrow.uppercased()).sectionLabelStyle()
                        .accessibilityIdentifier("review.eyebrow")
                    if row.preview != nil {
                        let playing = preview.rowID == row.id
                        Button(action: togglePreview) {
                            HStack(spacing: 4) {
                                Image(systemName: playing ? "stop.fill" : "play.fill").font(Typography.glyphPlaying)
                                Text(playing ? "Stop" : "Preview")
                                KeyCap("space")
                            }
                        }
                        .buttonStyle(SmallBorderedButtonStyle())
                        .accessibilityLabel(playing ? "Stop preview" : "Preview audio")
                        .accessibilityIdentifier("review.preview")
                    }
                }
                if let issue = row.issue {
                    let question = ReviewModel.question(for: issue)
                    Text(question ?? issue.message)
                        .font(Typography.question)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityAddTraits(.isHeader)
                        .accessibilityIdentifier("review.question")
                    if question != nil {
                        Text(issue.message)
                            .font(Typography.secondary)
                            .foregroundStyle(Palette.text2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    comparison(issue)
                    options
                    if let type = model.searchType {
                        if searching {
                            LibraryPicker(type: type, model: model) {
                                searching = false
                                keyboardFocus.wrappedValue = true
                            }
                        } else {
                            Button {
                                searching = true
                            } label: {
                                HStack(spacing: 6) {
                                    Text("Search the library for another…")
                                    KeyCap("/")
                                }
                            }
                            .accessibilityIdentifier("review.search")
                        }
                    }
                } else {
                    Text(row.outcome ?? "").font(Typography.question)
                    comparisonTable(candidate: nil)
                }
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("review.detail")
    }

    /// The candidate compared: the one picked, else the best (also while "New …" is the
    /// pick, the default when no candidate is likely: it shows why).
    @ViewBuilder private func comparison(_ issue: Components.Schemas.Issue) -> some View {
        let pick = model.pick(for: row)
        let candidate =
            issue.candidates.first { $0.id == pick?.candidateID }
            ?? (pick?.choice == .pickCandidate ? nil : issue.candidates.first)
        if !row.incoming.isEmpty, candidate != nil || pick?.candidateID != nil {
            comparisonTable(
                candidate: candidate.map { ($0.title, $0.subtitle, $0.detail) }
                    ?? pick.map { ($0.title, nil, $0.detail) })
        }
    }

    private func comparisonTable(candidate: (title: String, subtitle: String?, detail: String?)?) -> some View {
        let library: [String: String] =
            candidate.map { candidate in
                var values = [String(localized: "Title"): candidate.title, String(localized: "Name"): candidate.title]
                if let subtitle = candidate.subtitle, !subtitle.isEmpty {
                    values[String(localized: "Artist")] = subtitle
                    values[String(localized: "Note")] = subtitle
                }
                if let detail = candidate.detail, !detail.isEmpty {
                    values[String(localized: "Length")] = detail
                    values[String(localized: "Details")] = detail
                }
                return values
            } ?? [:]
        return Grid(alignment: .leading, horizontalSpacing: 0, verticalSpacing: 0) {
            GridRow {
                Text("")
                Text("Incoming").font(Typography.name)
                if candidate != nil { Text("In library").font(Typography.name) }
            }
            .padding(.vertical, 6)
            .background(Palette.side)
            ForEach(Array(row.incoming.enumerated()), id: \.offset) { _, fact in
                Divider().gridCellUnsizedAxes(.horizontal)
                GridRow {
                    Text(fact.0).foregroundStyle(Palette.text2).frame(width: 110, alignment: .leading)
                    Text(fact.1).frame(maxWidth: .infinity, alignment: .leading)
                    if candidate != nil {
                        Text(library[fact.0] ?? "—").frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(.vertical, 6)
            }
        }
        .font(Typography.body)
        .padding(.horizontal, 12)
        .overlay(RoundedRectangle(cornerRadius: Radius.card).strokeBorder(Palette.line, lineWidth: Metrics.hairline))
        .clipShape(RoundedRectangle(cornerRadius: Radius.card))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("review.comparison")
    }

    private var options: some View {
        let pick = model.pick(for: row)
        return VStack(alignment: .leading, spacing: 6) {
            ForEach(row.options) { option in
                OptionView(option: option, chosen: option.id == pick?.id) { model.choose(option, in: row) }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Decision")
        .accessibilityIdentifier("review.options")
    }
}

/// An option (padding 10 12, radius 8, 1 pt border; chosen: 2 pt `--sel` border on
/// `--selsoft`) with its key cap.
private struct OptionView: View {
    let option: ReviewModel.Option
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
                        Text(option.title).font(chosen ? Typography.name : Typography.body)
                        if let score = option.score {
                            Text("· score \(ImportFormat.score(score))")
                                .font(Typography.body.monospacedDigit())
                                .foregroundStyle(Palette.text2)
                        }
                    }
                    if let detail = option.detail, !detail.isEmpty {
                        Text(detail).font(Typography.secondary).foregroundStyle(Palette.text2)
                    }
                }
                Spacer(minLength: 8)
                if let key = option.key { KeyCap(key).centeredOnText() }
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
            [option.title, option.score.map { "score \(ImportFormat.score($0))" }, option.detail]
                .compactMap { $0 }.joined(separator: ", ")
        )
        .accessibilityAddTraits(chosen ? [.isSelected] : [])
        .accessibilityHint(option.key.map { "Key \($0)" } ?? "")
        .accessibilityIdentifier("review.option.\(option.id)")
    }
}

/// `.kbd`: min width 16, padding 0 4, 1 pt border, radius 4, 11 pt (the review sheets).
struct KeyCap: View {
    let key: String
    init(_ key: String) { self.key = key }

    var body: some View {
        Text(key)
            .font(Typography.meta)
            .foregroundStyle(Palette.text2)
            .padding(.horizontal, 4)
            .frame(minWidth: 16, minHeight: 16)
            .overlay(RoundedRectangle(cornerRadius: Radius.chip).strokeBorder(Palette.line, lineWidth: 1))
            .accessibilityHidden(true)
    }
}
