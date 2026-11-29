import AppKit
import EPAPI
import SwiftUI

/// A running job (padding 12, radius 10, `--side`): cover, title, source and start time,
/// Cancel; the four stages; the log.
struct ActiveJobCard: View {
    let job: ImportStore.Job

    @Environment(ImportStore.self) private var imports

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                CoverThumbnail(path: job.coverUrl, size: 36, radius: Radius.cover)
                VStack(alignment: .leading, spacing: 1) {
                    Text(job.displayTitle).font(Typography.name).lineLimit(1)
                    Text("\(job.sourceLabel) · started \(job.createdAt.formatted(date: .omitted, time: .shortened))")
                        .font(Typography.secondary)
                        .foregroundStyle(Palette.text2)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                if job.actions.contains(.cancel) {
                    Button("Cancel") { Task { await imports.perform(.cancel, on: job.id) } }
                        .accessibilityLabel("Cancel import of \(job.displayTitle)")
                        .accessibilityIdentifier("import.job.\(job.id).cancel")
                }
            }
            StageStrip(progress: job.progress)
            LogBox(entries: imports.logs[job.id] ?? [], id: "import.job.\(job.id).log")
        }
        .padding(12)
        .background(Palette.side, in: RoundedRectangle(cornerRadius: Radius.card))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("import.job.\(job.id)")
    }
}

/// Fetching metadata ✓ · Matching ✓ · Downloading · 3 of 5 · 62% · Applying.
private struct StageStrip: View {
    let progress: Components.Schemas.ProgressRead

    private static let steps: [Components.Schemas.ImportStep] = [.metadata, .matching, .downloading, .applying]

    var body: some View {
        let current = progress.step.flatMap { Self.steps.firstIndex(of: $0) } ?? 0
        HStack(alignment: .top, spacing: 8) {
            ForEach(Array(Self.steps.enumerated()), id: \.offset) { index, step in
                VStack(alignment: .leading, spacing: 4) {
                    GeometryReader { geometry in
                        ZStack(alignment: .leading) {
                            Capsule().fill(index < current ? Palette.text2 : Palette.line)
                            if index == current {
                                Capsule()
                                    .fill(Palette.accent)
                                    .frame(width: geometry.size.width * (progress.fraction ?? 0))
                            }
                        }
                    }
                    .frame(height: 4)
                    Text(label(step, index: index, current: current))
                        .font(index == current ? Typography.subheading : Typography.secondary)
                        .foregroundStyle(index > current ? Palette.text3 : Palette.text2)
                        .lineLimit(1)
                }
                .frame(maxWidth: .infinity)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("import.stages")
    }

    private func label(_ step: Components.Schemas.ImportStep, index: Int, current: Int) -> String {
        if index < current { return "✓ \(step.title)" }
        guard index == current else { return step.title }
        var parts = [step.title]
        if let total = progress.total, total > 0 {
            parts.append(String(localized: "\(min(progress.done + 1, total)) of \(total)"))
        }
        if let fraction = progress.fraction { parts.append("\(Int(fraction * 100))%") }
        return parts.joined(separator: " · ")
    }
}
