import AppKit
import EPAPI
import SwiftUI
import UniformTypeIdentifiers

/// The Import sheet: paste or drop a link (the server says what it is); below, every job — running ones with their stages and log, the rest
/// with what they are waiting for and their actions. Imports keep running after it closes.
struct ImportSheet: View {
    /// A link to start with (⌘V, a link-only track's Import…).
    let link: String?
    /// Whether the link field takes the keyboard (not when opened for the jobs, ⇧⌘I:
    /// then Return reviews the newest job waiting for a decision).
    var focusLink = true
    /// Opens the review sheet of a job (replaces this sheet).
    let review: (String) -> Void
    /// Opens the match review sheet (replaces this sheet).
    var reviewMatches: () -> Void = {}
    /// Opens the sheet that adds an album from MusicBrainz as metadata (replaces this sheet).
    var addAlbumFromMusicBrainz: () -> Void = {}
    /// Shows an entity in the Library: a release conflict's "Show existing", or what a job
    /// created.
    let show: (EntityRef) -> Void

    @Environment(ServerConnection.self) private var connection
    @Environment(ImportStore.self) private var imports
    @Environment(\.dismiss) private var dismiss
    @State private var draft: ImportDraft?
    @State private var dropTargeted = false
    @FocusState private var fieldFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            if let draft { start(draft) }
            HairlineDivider()
            jobs
            footer
        }
        .frame(width: 1000, height: 660)
        .background(Palette.bg)
        .overlay {
            if dropTargeted {
                RoundedRectangle(cornerRadius: Radius.sheet)
                    .strokeBorder(Palette.accent, style: StrokeStyle(lineWidth: 2, dash: [6, 4]))
                    .padding(4)
                    .allowsHitTesting(false)
            }
        }
        .onDrop(of: [.url], isTargeted: $dropTargeted, perform: drop)
        .onAppear {
            if draft == nil { draft = ImportDraft(connection: connection, text: link ?? "") }
            imports.queueShown(true)
            fieldFocused = focusLink
        }
        .onDisappear { imports.queueShown(false) }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("import.sheet")
    }

    // MARK: - Start

    private func start(_ draft: ImportDraft) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Import").font(Typography.sheetHeading)
                Spacer()
                Button("Add Album from MusicBrainz…", action: addAlbumFromMusicBrainz)
                    .buttonStyle(SmallBorderedButtonStyle())
                    .help("Add an album’s tracks and cover from MusicBrainz, without audio")
                    .accessibilityIdentifier("import.musicBrainzAlbum")
            }
            HStack(spacing: 8) {
                LinkField(draft: draft, focused: $fieldFocused, submit: { startDraft(draft) })
                Button {
                    startDraft(draft)
                } label: {
                    Text("Import ↩").frame(height: Metrics.largeButtonHeight - 12).padding(.horizontal, 6)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(!draft.canStart)
                .accessibilityLabel("Import")
                .accessibilityIdentifier("import.start")
            }
            if let error = draft.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("import.error")
            } else {
                Text(
                    "Paste a Bandcamp album, YouTube video or playlist, NTS episode or Mixcloud show. Imports keep running after you close it."
                )
                .font(Typography.secondary)
                .foregroundStyle(Palette.text2)
                .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 20)
    }

    private func startDraft(_ draft: ImportDraft) {
        guard draft.canStart else { return }
        Task {
            if let job = await draft.start() { imports.started(job) }
        }
    }

    /// A web link dropped anywhere on the sheet fills the field.
    private func drop(_ providers: [NSItemProvider]) -> Bool {
        guard let provider = providers.first, let draft else { return false }
        _ = provider.loadObject(ofClass: URL.self) { url, _ in
            guard let url, !url.isFileURL else { return }
            Task { @MainActor in draft.update(url.absoluteString) }
        }
        return true
    }
    // MARK: - Jobs

    private var jobs: some View {
        VStack(alignment: .leading, spacing: 0) {
            TextRow {
                Text("Jobs").sectionLabelStyle()
                Spacer()
                if imports.matchesToReview > 0 {
                    Button(action: reviewMatches) {
                        Text(
                            imports.matchesToReview == 1
                                ? "1 match to review" : "\(imports.matchesToReview) matches to review")
                    }
                    .buttonStyle(SmallBorderedButtonStyle())
                    .help("Radio entries MusicBrainz was not sure about (⌥⇧⌘I)")
                    .accessibilityIdentifier("import.matchReview")
                }
                if let watching = imports.summary?.watching, watching > 0 {
                    Text(watching == 1 ? "Watching 1 repository" : "Watching \(watching) repositories")
                        .font(Typography.secondary)
                        .foregroundStyle(Palette.text3)
                }
            }
            .padding(.horizontal, 24)
            .padding(.top, 14)
            .padding(.bottom, 8)
            if let error = imports.actionError {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .padding(.horizontal, 24)
                    .padding(.bottom, 6)
                    .accessibilityIdentifier("import.actionError")
            }
            ScrollView {
                LazyVStack(spacing: 0) {
                    if !imports.attentionJobs.isEmpty {
                        attentionSection
                            .padding(.horizontal, 16)
                            .padding(.bottom, 12)
                    }
                    let running = imports.otherJobs.filter { ImportStore.isRunning($0.state) }
                    ForEach(running, id: \.id) { job in
                        ActiveJobCard(job: job)
                            .padding(.horizontal, 16)
                            .padding(.bottom, 8)
                    }
                    ForEach(imports.otherJobs.filter { !ImportStore.isRunning($0.state) }, id: \.id) { job in
                        row(job).padding(.horizontal, 16)
                    }
                    if imports.jobs.isEmpty {
                        Text("No imports yet.")
                            .font(Typography.secondary)
                            .foregroundStyle(Palette.text3)
                            .frame(maxWidth: .infinity)
                            .padding(.top, 40)
                    }
                }
                .padding(.bottom, 12)
            }
            .accessibilityIdentifier("import.jobs")
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }

    /// Jobs waiting for a decision or failed (`attention=true`), above the others; left
    /// out while there are none.
    private var attentionSection: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Needs attention · \(imports.attentionJobs.count)")
                .sectionLabelStyle()
                .padding(.horizontal, 8)
                .padding(.bottom, 2)
                .accessibilityAddTraits(.isHeader)
            ForEach(imports.attentionJobs, id: \.id) { job in
                row(job)
            }
        }
        .padding(.top, 10)
        .padding(.horizontal, 4)
        .padding(.bottom, 4)
        .background(Palette.side, in: RoundedRectangle(cornerRadius: Radius.card))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("import.attention")
    }

    private func row(_ job: ImportStore.Job) -> some View {
        JobRow(
            job: job, reviewIsDefault: !fieldFocused && job.id == imports.firstToReview?.id,
            review: { review(job.id) }, show: show)
    }

    private var footer: some View {
        HStack {
            Spacer()
            Button("Done") { dismiss() }
                .keyboardShortcut(.cancelAction)
                .accessibilityIdentifier("import.done")
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 12)
        .background(Palette.side)
        .overlay(alignment: .top) { HairlineDivider() }
    }
}
