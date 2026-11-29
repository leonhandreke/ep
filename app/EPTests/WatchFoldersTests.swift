import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

/// The watched folders (Settings): added, paused and removed on the server.
@MainActor
@Suite(.timeLimit(.minutes(1)))
struct WatchFoldersTests {
    private static let folder =
        #"{"id": "w1", "created_at": "2026-11-17T20:00:00.000Z", "updated_at": "2026-11-17T20:00:00.000Z", "path": "/watch/Library", "host_path": "/Users/x/Music/Library", "enabled": true, "baseline_at": "2026-11-17T20:00:00.000Z", "status": "idle", "last_import_at": null}"#

    @Test func watchedFoldersAreAddedChangedAndRemovedOnTheServer() async throws {
        let enabled = Self.folder.replacingOccurrences(of: #""enabled": true"#, with: #""enabled": false"#)
            .replacingOccurrences(of: #""idle""#, with: #""paused""#)
        let server = StubServer([
            "/server": (.ok, Fixtures.server),
            "/watch-dirs": (.ok, "[]"),
            "PATCH /watch-dirs/w1": (.ok, enabled),
            "DELETE /watch-dirs/w1": (.noContent, ""),
        ])
        server.on(
            "POST /watch-dirs", replies: [(.created, Self.folder), (.conflict, #"{"detail": "watched already"}"#)])
        let folders = WatchFolders(connection: await stubConnection(server))
        await folders.load()
        #expect(folders.isLoaded && folders.folders.isEmpty)

        let added = try #require(await folders.add(path: "/Users/x/Music/Library"))
        #expect(added.displayPath == "/Users/x/Music/Library" && folders.folders.count == 1)
        #expect(await folders.add(path: "/Users/x/Music/Library") == nil)
        #expect(folders.error == "This folder is watched already.")

        await folders.setEnabled(false, for: "w1")
        let paused = try #require(folders.folders.first)
        #expect(!paused.enabled && paused.statusText() == "paused")
        await folders.remove("w1")
        #expect(folders.folders.isEmpty && folders.error == nil)
        let body = try #require(server.requests.first { $0.method == .post }?.body)
        #expect(try JSONSerialization.jsonObject(with: body) as? NSDictionary == ["path": "/Users/x/Music/Library"])
    }
}
