import AppKit
import EPAPI
import SwiftUI

/// What was answered in review, for a job queued again with the answers (not drawn in
/// the design; shown above the log of an expanded row): "Subject → answer" per line.
struct AnswerList: View {
    let issues: [Components.Schemas.Issue]
    let id: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(issues.count == 1 ? "1 answer given" : "\(issues.count) answers given")
                .font(Typography.subheading)
                .foregroundStyle(Palette.text2)
            ForEach(issues, id: \.id) { issue in
                Text("\(issue.subject.label) → \(ReviewModel.answerTitle(for: issue) ?? "")")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier(id)
    }
}

/// The log: mono 11 pt, line height 1.5, as high as its lines up to `maxHeight` (64 on
/// the running job's card; more in an expanded row, where a failure's lines are read),
/// then it scrolls, newest at the bottom.
struct LogBox: View {
    let entries: [Components.Schemas.LogEntry]
    let id: String
    var maxHeight: CGFloat = 64

    /// The lines' height, measured: a ScrollView in a lazy stack has no height of its own.
    @State private var contentHeight: CGFloat = 0

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(entries.enumerated()), id: \.offset) { index, entry in
                        Text("\(ImportFormat.clock(entry.at))  \(entry.message)")
                            .foregroundStyle(entry.level == .error ? Palette.danger : Palette.text2)
                            .id(index)
                    }
                    if entries.isEmpty { Text("No log yet.").foregroundStyle(Palette.text3) }
                }
                .font(Typography.mono)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
                .fixedSize(horizontal: false, vertical: true)
                .onGeometryChange(for: CGFloat.self, of: \.size.height) { contentHeight = $0 }
            }
            .frame(height: min(max(contentHeight, 28), maxHeight))
            .background(Palette.bg, in: RoundedRectangle(cornerRadius: Radius.button))
            .overlay(
                RoundedRectangle(cornerRadius: Radius.button).strokeBorder(Palette.line, lineWidth: Metrics.hairline)
            )
            .onChange(of: entries.count, initial: true) { _, count in
                if count > 0 { proxy.scrollTo(count - 1, anchor: .bottom) }
            }
        }
        .accessibilityLabel("Log")
        .accessibilityIdentifier(id)
    }
}
