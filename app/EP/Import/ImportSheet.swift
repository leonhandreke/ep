import AppKit
import EPAPI
import SwiftUI
import UniformTypeIdentifiers

/// The Import sheet (design 7.1): paste a link (the server says what it is) or choose or
/// drop a folder; below, every job — running ones with their stages and log, the rest
/// with what they are waiting for and their actions. Imports keep running after it closes.
struct ImportSheet: View {
    /// A link to start with (⌘V, a link-only track's Import…).
    let link: String?
    /// Whether the link field takes the keyboard (not when opened for the jobs, ⇧⌘I:
    /// then Return reviews the newest job waiting for a decision).
    var focusLink = true
    /// Opens the review sheet of a job (replaces this sheet).
    let review: (String) -> Void
    /// Shows an album already in the library (a release conflict's "Show existing").
    let showExisting: (EntityRef) -> Void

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
        .onDrop(of: [.fileURL, .url], isTargeted: $dropTargeted, perform: drop)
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
            Text("Import").font(Typography.sheetHeading)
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
                Button {
                    chooseFolder(draft)
                } label: {
                    Text("Choose folder…").frame(height: Metrics.largeButtonHeight - 12).padding(.horizontal, 4)
                }
                .controlSize(.large)
                .disabled(draft.isStarting)
                .accessibilityIdentifier("import.chooseFolder")
            }
            if let error = draft.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("import.error")
            } else {
                Text(
                    "Paste a Bandcamp album, YouTube video or playlist, or NTS episode — or drop a folder anywhere on this sheet. Imports keep running after you close it."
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

    private func chooseFolder(_ draft: ImportDraft) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = String(localized: "Import")
        panel.message = String(localized: "Choose a folder of audio files. It is imported in place, not copied.")
        if case .connected(let server) = connection.state,
            let root = server.mediaRoots.lazy.compactMap({ $0.hostPath ?? $0.path }).first(where: {
                FileManager.default.fileExists(atPath: $0)
            })
        {
            panel.directoryURL = URL(fileURLWithPath: root)
        }
        let window = NSApp.keyWindow
        let handle = { (response: NSApplication.ModalResponse) in
            guard response == .OK, let url = panel.url else { return }
            startFolder(url, draft: draft)
        }
        if let window {
            panel.beginSheetModal(for: window, completionHandler: handle)
        } else {
            handle(panel.runModal())
        }
    }

    private func startFolder(_ url: URL, draft: ImportDraft) {
        Task {
            if let job = await draft.startFolder(path: url.path) { imports.started(job) }
        }
    }

    /// A folder dropped anywhere on the sheet is imported; a web link fills the field.
    private func drop(_ providers: [NSItemProvider]) -> Bool {
        guard let provider = providers.first, let draft else { return false }
        _ = provider.loadObject(ofClass: URL.self) { url, _ in
            guard let url else { return }
            Task { @MainActor in
                if url.isFileURL {
                    var isDirectory: ObjCBool = false
                    if FileManager.default.fileExists(atPath: url.path, isDirectory: &isDirectory),
                        isDirectory.boolValue
                    {
                        startFolder(url, draft: draft)
                    }
                } else {
                    draft.update(url.absoluteString)
                }
            }
        }
        return true
    }

    // MARK: - Jobs

    private var jobs: some View {
        VStack(alignment: .leading, spacing: 0) {
            TextRow {
                Text("Jobs").sectionLabelStyle()
                Spacer()
                if let watching = imports.summary?.watching, watching > 0 {
                    Text(watching == 1 ? "Watching 1 folder" : "Watching \(watching) folders")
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
            review: { review(job.id) }, showExisting: showExisting)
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
