import EPAPI
import Foundation
import Observation

/// A recording's sources (board 5, decision 6): every file, range and link it can be
/// played or fetched from, which one is preferred, and the changes the popover makes:
/// choosing the preferred source (or back to the default), locating a missing file, and
/// adding a file or a link. Each change answers with the recording's sources (which one
/// can be chosen, is preferred, will play); `onChange` lets the window reload what shows
/// play states.
@Observable
final class SourcesStore {
    let recordingID: String
    private(set) var sources: [Components.Schemas.RecordingSourceRead] = []
    private(set) var phase = LoadPhase.idle
    /// The last change failed (shown in the popover until the next one).
    private(set) var error: String?

    @ObservationIgnored var onChange: (() -> Void)?
    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private var task: Task<Void, Never>?

    init(recordingID: String, connection: ServerConnection) {
        self.recordingID = recordingID
        self.connection = connection
    }

    /// The option shown as chosen: the preferred source, else the one that will play.
    var chosenID: String? {
        (sources.first(where: \.preferred) ?? sources.first(where: \.willPlay))?.source.id
    }

    var hasPreference: Bool { sources.contains(where: \.preferred) }

    func load() {
        if sources.isEmpty { phase = .loading }
        let client = connection.client
        let id = recordingID
        run(changes: false) { try await client.listRecordingSources(path: .init(id: id)).ok.body.json }
    }

    /// Makes `sourceID` the one that plays; nil goes back to the default.
    func choose(_ sourceID: String?) {
        let client = connection.client
        let id = recordingID
        run {
            try await client.setPreferredSource(path: .init(id: id), body: .json(.init(sourceId: sourceID))).ok.body
                .json
        }
    }

    /// Locate…: the file of `fileSourceID` is now at `path` (a path on this Mac; the
    /// server maps it to its own).
    func locate(_ fileSourceID: String, at path: String) {
        let client = connection.client
        let id = recordingID
        run {
            try await client.updateRecordingSource(
                path: .init(id: id, sourceId: fileSourceID), body: .json(.init(uri: path))
            ).ok.body.json
        }
    }

    /// Adds a file on this Mac as a source of the recording.
    func addFile(at path: String) {
        let client = connection.client
        let id = recordingID
        run {
            try await client.addRecordingSource(path: .init(id: id), body: .json(.init(kind: .file, uri: path)))
                .created.body.json
        }
    }

    /// Adds a link (Bandcamp, YouTube, …) as a source; the server says what kind it is.
    func addLink(_ text: String) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let client = connection.client
        let id = recordingID
        run {
            let info = try await client.classifyLink(query: .init(url: text)).ok.body.json
            guard let kind = info.sourceKind, kind != .file, kind != .slice else {
                throw SourcesError.unknownLink
            }
            return try await client.addRecordingSource(
                path: .init(id: id), body: .json(.init(kind: kind, uri: info.url ?? text))
            ).created.body.json
        }
    }

    /// Waits for the change in flight (tests).
    func settle() async { await task?.value }

    /// Runs a request that answers with the sources (after the one in flight); a change
    /// (not a load) then tells the window.
    private func run(
        changes: Bool = true, _ request: @escaping () async throws -> [Components.Schemas.RecordingSourceRead]
    ) {
        error = nil
        let previous = task
        task = Task {
            await previous?.value
            do {
                sources = try await request()
                phase = .loaded
                if changes { onChange?() }
            } catch {
                guard !ServerConnection.isCancellation(error) else { return }
                if case SourcesError.unknownLink = error {
                    self.error = String(localized: "EP doesn’t know this kind of link.")
                } else {
                    self.error = String(localized: "Couldn’t change the sources.")
                }
                if sources.isEmpty { phase = .failed(String(localized: "Couldn’t load the sources.")) }
                connection.reportFailure(error)
            }
        }
    }

    private enum SourcesError: Error { case unknownLink }
}
