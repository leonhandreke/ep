import AppKit
import EPAPI
import SwiftUI

/// A job row (min height 48, grid `22px 1fr 180px 130px auto`): state icon, title over
/// detail, source, time, actions; a click on the title shows the log. Below, what the job's
/// last apply created (album, loose recordings, new artists) as chips that show it in the Library.
struct JobRow: View {
    let job: ImportStore.Job
    /// Return reviews this job (the newest waiting, while the link field has no focus).
    let reviewIsDefault: Bool
    let review: () -> Void
    /// Shows an entity in the Library: the album a release conflict found, or one the job created.
    let show: (EntityRef) -> Void

    @Environment(ImportStore.self) private var imports

    private var isExpanded: Bool { imports.expanded.contains(job.id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            TextRow(spacing: 12) {
                stateIcon.frame(width: 22).centeredOnText()
                Button {
                    imports.toggleLog(job.id)
                } label: {
                    TextRow(spacing: 4) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(job.displayTitle).font(Typography.name).lineLimit(1)
                            Text(detail.text)
                                .font(Typography.secondary)
                                .foregroundStyle(detail.color)
                                .lineLimit(2)
                                .accessibilityIdentifier("import.job.\(job.id).detail")
                        }
                        Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                            .font(Typography.glyphMini)
                            .foregroundStyle(Palette.text3)
                            .centeredOnText()
                            .accessibilityHidden(true)
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(job.displayTitle), \(detail.text)")
                .accessibilityHint(isExpanded ? "Hides the log" : "Shows the log")
                .accessibilityIdentifier("import.job.\(job.id).toggleLog")
                Text(job.sourceLabel)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
                    .frame(width: 170, alignment: .leading)
                Text(Format.time(job.createdAt))
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
                    .lineLimit(1)
                    .frame(width: 90, alignment: .leading)
                actions.centeredOnText()
            }
            if !job.createdEntities.isEmpty {
                FlowLayout(spacing: 6) {
                    ForEach(job.createdEntities, id: \.id) { entity in
                        CreatedChip(entity: entity, id: "import.job.\(job.id).created.\(entity.id)") {
                            show(EntityRef(type: entity._type, id: entity.id))
                        }
                    }
                }
                .padding(.leading, 34)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("import.job.\(job.id).created")
            }
            if isExpanded {
                VStack(alignment: .leading, spacing: 6) {
                    if ImportStore.isActive(job.state), let answered = imports.answered[job.id], !answered.isEmpty {
                        AnswerList(issues: answered, id: "import.job.\(job.id).answers")
                    }
                    LogBox(entries: imports.logs[job.id] ?? [], id: "import.job.\(job.id).log", maxHeight: 180)
                }
                .padding(.leading, 34)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .frame(minHeight: RowHeight.jobMin)
        .overlay(alignment: .bottom) { HairlineDivider() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("import.job.\(job.id)")
    }

    @ViewBuilder private var actions: some View {
        HStack(spacing: 6) {
            if job.actions.contains(.review) {
                Button("Review", action: review)
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(reviewIsDefault ? .defaultAction : nil)
                    .accessibilityLabel("Review \(job.displayTitle)")
                    .accessibilityIdentifier("import.job.\(job.id).review")
            }
            if let existing = job.existing {
                Button("Show existing") { show(EntityRef(type: existing._type, id: existing.id)) }
                    .accessibilityIdentifier("import.job.\(job.id).showExisting")
            }
            // Retry and Dismiss on a job that failed or waits; a done job
            // can be retried through the API, but the row does not offer it.
            if job.actions.contains(.retry), job.state != .done {
                Button(job.counts.failed > 0 ? "Retry \(job.counts.failed)" : "Retry") {
                    Task { await imports.perform(.retry, on: job.id) }
                }
                .accessibilityLabel("Retry \(job.displayTitle)")
                .accessibilityIdentifier("import.job.\(job.id).retry")
            }
            if job.actions.contains(.dismiss) {
                Button("Dismiss") { Task { await imports.perform(.dismiss, on: job.id) } }
                    .accessibilityLabel("Dismiss \(job.displayTitle)")
                    .accessibilityIdentifier("import.job.\(job.id).dismiss")
            }
            if job.actions.contains(.cancel) {
                Button("Cancel") { Task { await imports.perform(.cancel, on: job.id) } }
                    .accessibilityLabel("Cancel import of \(job.displayTitle)")
                    .accessibilityIdentifier("import.job.\(job.id).cancel")
            }
        }
        .fixedSize()
        // A fixed column, so source and time line up from row to row.
        .frame(width: Self.actionsWidth, alignment: .trailing)
    }

    /// Wide enough for Review, Show existing, Retry and Dismiss side by side.
    private static let actionsWidth: CGFloat = 300

    @ViewBuilder private var stateIcon: some View {
        switch job.state.known {
        case .needsReview where job.onlyFailures, .failed:
            Image(systemName: "xmark.circle").foregroundStyle(Palette.danger)
                .accessibilityLabel("Failed")
        case .needsReview:
            Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Palette.warn)
                .accessibilityLabel("Needs review")
        case .queued:
            Image(systemName: "clock").foregroundStyle(Palette.text3)
                .accessibilityLabel("Waiting")
        case .waitingForProxy:
            Image(systemName: "network.slash").foregroundStyle(Palette.text3)
                .accessibilityLabel("Waiting for Proxy")
        case .done:
            Image(systemName: "checkmark").foregroundStyle(Palette.text3)
                .accessibilityLabel("Done")
        case nil:  // a state a newer server added
            Image(systemName: "questionmark.circle").foregroundStyle(Palette.text3)
                .accessibilityLabel(job.state.rawValue)
        default:
            ProgressView().controlSize(.mini)
        }
    }

    /// The second line, by state.
    private var detail: (text: String, color: Color) {
        switch job.state.known {
        case .needsReview where job.onlyFailures:
            let message = job.firstIssue?.message ?? String(localized: "Some items failed")
            let imported = job.importedTracks
            let parts = [
                job.counts.tracks > 0 ? "\(message) (\(job.counts.failed) of \(job.counts.tracks))." : "\(message).",
                imported > 0 ? String(localized: "\(imported) imported.") : nil,
            ]
            return (parts.compactMap { $0 }.joined(separator: " "), Palette.danger)
        case .needsReview:
            let open = job.openIssues
            let text =
                open == 1
                ? String(localized: "Needs review · 1 question") : String(localized: "Needs review · \(open) questions")
            if job.firstIssue?.kind.known == .releaseConflict, let message = job.firstIssue?.message {
                return (message, Palette.danger)
            }
            return (text, Palette.warn)
        case .failed:
            return (job.error ?? job.firstIssue?.message ?? String(localized: "Failed"), Palette.danger)
        case .queued:
            if let ahead = job.waitingFor.flatMap(imports.job(id:)) {
                return (String(localized: "Waiting · starts after \(ahead.title ?? ahead.displayTitle)"), Palette.text2)
            }
            return (String(localized: "Waiting"), Palette.text2)
        case .waitingForProxy:
            return (
                String(localized: "Waiting for Proxy · goes on when an EP app is open to lend its connection"),
                Palette.text2
            )
        case .done:
            return (job.doneDetail, Palette.text2)
        case nil:
            return (job.error ?? job.firstIssue?.message ?? job.state.rawValue, Palette.text2)
        default:
            return (String(localized: "Running"), Palette.text2)
        }
    }
}

/// Something the job created, as a chip: its kind ("Album", "Track", "Artist") and title; a
/// click shows it in the Library.
private struct CreatedChip: View {
    let entity: Components.Schemas.EntityRead
    let id: String
    let open: () -> Void

    var body: some View {
        let kind = EntitySummary(entity).pill
        Button(action: open) {
            TextRow(spacing: 4) {
                Text(kind)
                    .font(Typography.meta)
                    .foregroundStyle(Palette.text3)
                Text(entity.title)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.accent)
                    .lineLimit(1)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Palette.chip, in: Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .pointerStyle(.link)
        .help("Show \(entity.title) in the Library")
        .accessibilityLabel("\(kind) \(entity.title)")
        .accessibilityHint("Shows it in the Library")
        .accessibilityIdentifier(id)
    }
}
