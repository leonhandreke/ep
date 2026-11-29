import AppKit
import EPAPI
import SwiftUI

/// The left pane: one row per question (padding 9 10, radius 8, grid `52px 1fr`): time,
/// "Artist — Title", the question, and the current pick as an outlined pill with its score.
struct QuestionList: View {
    let model: ReviewModel

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(model.visibleRows) { row in
                        QuestionRow(
                            row: row, pick: model.pick(for: row), selected: row.id == model.selectedID,
                            accepted: model.accepted.contains(row.id)
                        )
                        .id(row.id)
                        .onTapGesture { model.select(row.id) }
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
        .accessibilityLabel("Questions")
        .accessibilityIdentifier("review.questions")
    }
}

private struct QuestionRow: View {
    let row: ReviewModel.Row
    let pick: ReviewModel.Option?
    let selected: Bool
    let accepted: Bool

    var body: some View {
        TextRow(spacing: 8) {
            Text(row.time.map { (row.timeIsEstimate ? "~" : "") + $0 } ?? "")
                .font(Typography.body.monospacedDigit())
                .italic(row.timeIsEstimate)
                // 52 pt in the design, which has no episode past an hour: "~1:30:03" needs more.
                .lineLimit(1)
                .minimumScaleFactor(0.8)
                .frame(width: 62, alignment: .leading)
            VStack(alignment: .leading, spacing: 3) {
                Text(row.title).font(Typography.name).lineLimit(1)
                Text(row.question).font(Typography.secondary).lineLimit(2)
                    .foregroundStyle(selected ? Palette.selText.opacity(0.9) : Palette.text2)
                if let pick {
                    HStack(spacing: 6) {
                        Text(pick.title)
                            .font(Typography.secondary)
                            .lineLimit(1)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 1)
                            .overlay(Capsule().strokeBorder(selected ? Palette.selText : Palette.line, lineWidth: 1))
                        if let score = pick.score {
                            Text(ImportFormat.score(score)).font(Typography.secondary.monospacedDigit())
                        }
                        if accepted {
                            Image(systemName: "checkmark").font(.system(size: 10, weight: .bold))
                                .accessibilityLabel("Accepted")
                        }
                    }
                    .foregroundStyle(selected ? Palette.selText : Palette.text2)
                }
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
        .accessibilityIdentifier("review.row.\(row.id)")
    }
}
