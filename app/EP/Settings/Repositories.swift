import EPAPI
import Foundation
import Observation

/// The server's repositories (Settings §10): the named directories its files live in, set
/// in the server's settings and shown read-only (`GET /repositories`). A scan
/// (`POST /repositories/{name}/scan`) queues imports of the album folders in one that are
/// not imported yet. One store for the app, loaded when Settings shows it.
@Observable
final class Repositories {
    typealias Repository = Components.Schemas.RepositoryRead

    private(set) var repositories: [Repository] = []
    private(set) var isLoaded = false
    /// The repository a scan is running for.
    private(set) var scanning: String?
    /// What the last scan did, per repository: "Queued 3 imports", "Nothing new to import".
    private(set) var scanResults: [String: String] = [:]
    /// The last request's failure, in words.
    private(set) var error: String?

    /// A scan queued imports (the import queue polls).
    @ObservationIgnored var onQueued: (() -> Void)?
    @ObservationIgnored private let connection: ServerConnection

    init(connection: ServerConnection) {
        self.connection = connection
    }

    func load() async {
        do {
            repositories = try await connection.client.listRepositories().ok.body.json
            isLoaded = true
            error = nil
        } catch {
            fail(error, String(localized: "Couldn’t load the repositories."))
        }
    }

    /// Queues imports of what is in the repository and not imported yet; the number queued
    /// (also in `scanResults`).
    @discardableResult
    func scan(_ name: String) async -> Int? {
        scanning = name
        defer { scanning = nil }
        do {
            let jobs = try await connection.client.scanRepository(path: .init(name: name)).ok.body.json
            scanResults[name] = SettingsFormat.scanResult(jobs.count)
            error = nil
            if !jobs.isEmpty { onQueued?() }
            await load()
            return jobs.count
        } catch {
            scanResults[name] = nil
            fail(error, String(localized: "Couldn’t scan “\(name)”."))
            return nil
        }
    }

    private func fail(_ error: any Error, _ message: String) {
        guard !ServerConnection.isCancellation(error) else { return }
        connection.reportFailure(error)
        self.error = message
    }
}

extension Components.Schemas.LibraryCountsRead {
    /// Nothing in the library and no radio either: the first launch (§11.1).
    var isEmptyLibrary: Bool {
        artists + radioOnlyArtists + releaseGroups + radioOnlyReleaseGroups + recordings + radioShows + radioEpisodes
            == 0
    }
}
