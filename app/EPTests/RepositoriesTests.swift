import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

/// The server's repositories (Settings): listed read-only, and scanned.
@MainActor
@Suite(.timeLimit(.minutes(1)))
struct RepositoriesTests {
    private static let repositories = """
        [{"name": "library", "uri": "ep://library/", "managed": true, "watched": false, "baseline_at": null,
          "status": "idle", "last_import_at": null},
         {"name": "downloads", "uri": "ep://downloads/", "managed": false, "watched": true,
          "baseline_at": "2026-11-17T20:00:00.000Z", "status": "importing", "last_import_at": "2026-11-17T21:02:00.000Z"}]
        """

    private static func job(_ id: String) -> String {
        "{\(ImportFixtures.fields(id, state: "queued", input: "ep://library/Album%20\(id)", repository: "library"))}"
    }

    @Test func listsTheRepositoriesWithWhatEachIs() async throws {
        let server = StubServer(["/api/server": (.ok, Fixtures.server), "/api/repositories": (.ok, Self.repositories)])
        let repositories = Repositories(connection: await stubConnection(server))
        await repositories.load()
        try #require(repositories.isLoaded && repositories.repositories.count == 2)
        let (library, downloads) = (repositories.repositories[0], repositories.repositories[1])
        #expect(library.roleText == "managed" && library.statusText() == "idle")
        let since = try #require(Format.day(downloads.baselineAt))
        #expect(downloads.roleText == "watched since \(since)")
        #expect(downloads.statusText() == "importing")
    }

    @Test func aScanSaysHowManyImportsItQueued() async throws {
        let server = StubServer(["/api/server": (.ok, Fixtures.server), "/api/repositories": (.ok, Self.repositories)])
        server.on(
            "POST /api/repositories/library/scan",
            replies: [(.ok, "[\(Self.job("j1")), \(Self.job("j2"))]"), (.ok, "[]"), (.notFound, #"{"detail": "x"}"#)])
        let repositories = Repositories(connection: await stubConnection(server))
        var queued = 0
        repositories.onQueued = { queued += 1 }

        #expect(await repositories.scan("library") == 2)
        #expect(repositories.scanResults["library"] == "Queued 2 imports" && queued == 1)
        #expect(repositories.isLoaded && repositories.error == nil)
        // Nothing new: said so, and the import queue is left alone.
        #expect(await repositories.scan("library") == 0)
        #expect(repositories.scanResults["library"] == "Nothing new to import" && queued == 1)
        #expect(await repositories.scan("library") == nil)
        #expect(repositories.error == "Couldn’t scan “library”." && repositories.scanResults["library"] == nil)
        // A scan of the whole repository: no folder sent.
        let scans = server.requests.filter { $0.method == .post }
        #expect(scans.count == 3 && scans.allSatisfy { $0.body == nil })
    }
}
