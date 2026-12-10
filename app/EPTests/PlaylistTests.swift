import EPAPI
import Foundation
import HTTPTypes
import Synchronization
import Testing

@testable import EP

/// The playlists part of the server, kept in memory on a `StubServer`: the list (by name),
/// a playlist with its items, and every change, answered as the server does. An item's
/// title is the ID it was added by. `refusing` answers every playlist request with that
/// status instead.
nonisolated final class PlaylistServer: @unchecked Sendable {
    struct Playlist {
        var id: String
        var name: String
        /// Item IDs and titles, in order.
        var items: [(id: String, title: String)] = []
    }

    let stub = StubServer(["/api/server": Fixtures.server])
    private let state: Mutex<(playlists: [Playlist], next: Int)>
    private let refusal = Mutex<HTTPResponse.Status?>(nil)

    init(_ playlists: [Playlist] = []) {
        state = Mutex((playlists, 0))
        route("/api/playlists") { server, request in
            .json(server.list(containing: request.query("recording_id")))
        }
        route("POST /api/playlists") { server, request in
            let name = request.json?["name"] as? String ?? ""
            let playlist = server.state.withLock { state in
                state.next += 1
                let playlist = Playlist(id: "p-new\(state.next)", name: name)
                state.playlists.append(playlist)
                return playlist
            }
            return .json(Self.summary(playlist), status: .created)
        }
        route("/api/playlists/:id") { server, request in
            server.change(request) { _ in .ok }
        }
        route("PATCH /api/playlists/:id") { server, request in
            let name = request.json?["name"] as? String ?? ""
            return server.change(request, summary: true) { playlist in
                playlist.name = name
                return .ok
            }
        }
        route("DELETE /api/playlists/:id") { server, request in
            let id = request.params["id"]
            let removed = server.state.withLock { state in
                let before = state.playlists.count
                state.playlists.removeAll { $0.id == id }
                return before - state.playlists.count
            }
            return removed == 0 ? .notFound : Self.Response(status: .noContent, json: nil)
        }
        route("POST /api/playlists/:id/items") { server, request in
            let body = request.json ?? [:]
            let title = ["track_id", "recording_id", "episode_track_id"].lazy.compactMap { body[$0] as? String }.first
            let position = body["position"] as? Int
            let id = server.state.withLock { state in
                state.next += 1
                return "i-new\(state.next)"
            }
            return server.change(request, status: .created) { playlist in
                guard let title else { return .unprocessableContent }
                playlist.items.insert((id, title), at: min(position ?? playlist.items.count, playlist.items.count))
                return .ok
            }
        }
        route("DELETE /api/playlists/:id/items") { server, request in
            let ids = Set(request.query.filter { $0.name == "item_id" }.compactMap(\.value))
            return server.change(request) { playlist in
                guard !ids.isEmpty, ids.isSubset(of: playlist.items.map(\.id)) else { return .notFound }
                playlist.items.removeAll { ids.contains($0.id) }
                return .ok
            }
        }
        route("PUT /api/playlists/:id/items/order") { server, request in
            let order = request.json?["item_ids"] as? [String] ?? []
            return server.change(request) { playlist in
                guard order.sorted() == playlist.items.map(\.id).sorted() else { return .unprocessableContent }
                let titles = Dictionary(uniqueKeysWithValues: playlist.items.map { ($0.id, $0.title) })
                playlist.items = order.map { ($0, titles[$0]!) }
                return .ok
            }
        }
    }

    typealias Response = StubServer.Response

    /// Answers every playlist request with `status` from now on (nil: as the server).
    func refuse(_ status: HTTPResponse.Status?) { refusal.withLock { $0 = status } }

    /// The playlists as the server has them now.
    var playlists: [Playlist] { state.withLock { $0.playlists } }

    /// Changes the server's playlists behind the app's back (another window, another app).
    func edit(_ change: (inout [Playlist]) -> Void) { state.withLock { change(&$0.playlists) } }

    private func route(_ route: String, _ answer: @escaping @Sendable (PlaylistServer, StubServer.Request) -> Response)
    {
        stub.on(route) { [weak self] request in
            guard let self else { return .notFound }
            if let status = refusal.withLock({ $0 }) { return .json(#"{"detail": "refused"}"#, status: status) }
            return answer(self, request)
        }
    }

    /// Changes the playlist `:id` and answers with it as it then is (detail, or its line
    /// in the list), or with the status `change` gives instead of `.ok`.
    private func change(
        _ request: StubServer.Request, status: HTTPResponse.Status = .ok, summary: Bool = false,
        _ change: (inout Playlist) -> HTTPResponse.Status
    ) -> Response {
        state.withLock { state in
            guard let index = state.playlists.firstIndex(where: { $0.id == request.params["id"] }) else {
                return .notFound
            }
            var playlist = state.playlists[index]
            let result = change(&playlist)
            guard result == .ok else { return .json(#"{"detail": "no"}"#, status: result) }
            state.playlists[index] = playlist
            return .json(summary ? Self.summary(playlist) : Self.detail(playlist), status: status)
        }
    }

    private func list(containing recordingID: String?) -> String {
        let playlists = state.withLock { $0.playlists }
            .filter { playlist in recordingID.map { id in playlist.items.contains { $0.title == id } } ?? true }
            .sorted { $0.name.lowercased() < $1.name.lowercased() }
        let lines = playlists.map { playlist in
            Self.summary(
                playlist, matching: recordingID.map { id in playlist.items.filter { $0.title == id }.map(\.id) })
        }
        return "[\(lines.joined(separator: ","))]"
    }

    static func summary(_ playlist: Playlist, matching: [String]? = nil) -> String {
        let matching = (matching ?? []).map { "\"\($0)\"" }.joined(separator: ",")
        return
            #"{"id": "\#(playlist.id)", \#(LibraryFixtures.stamp), "name": "\#(playlist.name)", "item_count": \#(playlist.items.count), "length_ms": \#(playlist.items.count * 4000), "matching_item_ids": [\#(matching)]}"#
    }

    static func detail(_ playlist: Playlist) -> String {
        let items = playlist.items.enumerated().map { position, item in
            PlaylistFixtures.item(item.id, position, kind: "recording", title: item.title, playback: nil)
        }
        return String(summary(playlist).dropLast()) + #", "items": [\#(items.joined(separator: ","))]}"#
    }
}

private typealias Playlist = PlaylistServer.Playlist

/// "Night drive" (p1: i1 Hunter, i2 Jóga, i3 Cocoon) and "ambient" (p2, empty).
private func playlistServer() -> PlaylistServer {
    PlaylistServer([
        Playlist(id: "p1", name: "Night drive", items: [("i1", "Hunter"), ("i2", "Jóga"), ("i3", "Cocoon")]),
        Playlist(id: "p2", name: "ambient"),
    ])
}

@MainActor
private func loadedStore(_ server: PlaylistServer) async -> PlaylistStore {
    let store = PlaylistStore(connection: await stubConnection(server.stub))
    store.reload()
    await store.settle()
    return store
}

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct PlaylistStoreTests {
    @Test func reloadListsThePlaylistsAndForgetsLoadedOnesGoneElsewhere() async throws {
        let server = playlistServer()
        let store = PlaylistStore(connection: await stubConnection(server.stub))
        #expect(store.phase == .idle)
        store.reload()
        #expect(store.phase == .loading)
        await store.settle()
        #expect(store.phase == .loaded)
        #expect(store.playlists.map(\.name) == ["ambient", "Night drive"])
        #expect(store.playlists.map(\.itemCount) == [0, 3])

        store.load("p1")
        store.load("p2")
        await store.settle()
        #expect(store.details["p1"]?.items.map(\.title) == ["Hunter", "Jóga", "Cocoon"])

        server.edit { $0.removeAll { $0.id == "p1" } }
        store.reload()
        #expect(store.phase == .loaded)  // the list stays meanwhile
        await store.settle()
        #expect(store.playlists.map(\.id) == ["p2"])
        #expect(store.details["p1"] == nil && store.details["p2"] != nil)
    }

    @Test func reloadForgetsTheLoadErrorsOfPlaylistsGoneElsewhere() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        server.refuse(.internalServerError)
        store.load("p1")
        store.load("p2")
        await store.settle()
        #expect(store.detailErrors.keys.sorted() == ["p1", "p2"])

        server.refuse(nil)
        server.edit { $0.removeAll { $0.id == "p1" } }
        store.reload()
        await store.settle()
        #expect(store.detailErrors.keys.sorted() == ["p2"])  // still in the list: kept
    }

    @Test func aFailedReloadSaysSo() async throws {
        let server = playlistServer()
        server.refuse(.internalServerError)
        let store = await loadedStore(server)
        #expect(store.phase == .failed(String(localized: "Couldn’t load playlists.")))
        #expect(store.playlists.isEmpty)

        server.refuse(nil)
        store.reload()
        await store.settle()
        #expect(store.phase == .loaded && store.playlists.count == 2)
    }

    @Test func aPlaylistThatCannotBeLoadedSaysSoUntilItLoads() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        store.load("gone")
        await store.settle()
        #expect(store.detailErrors["gone"] == String(localized: "Couldn’t load this playlist."))
        #expect(store.details["gone"] == nil)

        server.refuse(.internalServerError)
        store.load("p1")
        await store.settle()
        #expect(store.detailErrors["p1"] != nil)
        server.refuse(nil)
        store.load("p1")
        await store.settle()
        #expect(store.detailErrors["p1"] == nil && store.details["p1"]?.items.count == 3)
    }

    /// Loading a playlist brings its line in the list up to date.
    @Test func aLoadedPlaylistUpdatesItsLineInTheList() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        server.edit { $0[0].items.append(("i4", "Unravel")) }
        store.load("p1")
        await store.settle()
        #expect(store.playlists.first { $0.id == "p1" }?.itemCount == 4)
        #expect(store.playlists.map(\.name) == ["ambient", "Night drive"])
    }

    @Test func aNewPlaylistGoesInNameOrder() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        let revision = store.revision

        let created = try #require(await store.create(name: "Morning"))
        #expect(created.name == "Morning" && created.itemCount == 0)
        #expect(store.playlists.map(\.name) == ["ambient", "Morning", "Night drive"])
        #expect(store.revision == revision + 1 && store.error == nil)
        #expect(server.stub.requests("POST /api/playlists").last?.json == ["name": "Morning"])
        #expect(server.playlists.contains { $0.id == created.id })
    }

    @Test func aFailedChangeSaysWhatItCouldNotDoUntilTheNext() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        let revision = store.revision
        server.refuse(.unprocessableContent)

        #expect(await store.create(name: "Morning") == nil)
        #expect(store.error == String(localized: "Couldn’t create the playlist."))
        #expect(store.revision == revision + 1)  // bumped all the same
        #expect(store.playlists.count == 2)
        await store.rename("p1", to: "x")
        #expect(store.error == String(localized: "Couldn’t rename the playlist."))
        await store.delete("p1")
        #expect(store.error == String(localized: "Couldn’t delete the playlist."))
        await store.add(.init(trackId: "t9"), to: "p1")
        #expect(store.error == String(localized: "Couldn’t add to the playlist."))
        await store.remove(["i1"], from: "p1")
        #expect(store.error == String(localized: "Couldn’t remove from the playlist."))
        #expect(store.playlists.map(\.name) == ["ambient", "Night drive"])

        store.dismissError()
        #expect(store.error == nil)
        await store.rename("p1", to: "x")
        server.refuse(nil)
        await store.rename("p1", to: "Night drive")
        #expect(store.error == nil)  // the next change clears it
    }

    @Test func anUnreachableServerIsReported() async throws {
        let server = playlistServer()
        let connection = await stubConnection(server.stub)
        let store = PlaylistStore(connection: connection)
        server.stub.on("POST /api/playlists") { _ in throw URLError(.cannotConnectToHost) }
        #expect(await store.create(name: "Morning") == nil)
        #expect(store.error == String(localized: "Couldn’t create the playlist."))
        #expect(!connection.isConnected)
    }

    @Test func renamingMovesItInTheListAndRenamesItsItems() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        store.load("p1")
        await store.settle()

        await store.rename("p1", to: "Afternoon")
        #expect(store.playlists.map(\.name) == ["Afternoon", "ambient"])
        #expect(store.details["p1"]?.name == "Afternoon")
        #expect(store.details["p1"]?.items.count == 3)
        #expect(server.stub.requests("PATCH /api/playlists/:id").last?.json == ["name": "Afternoon"])
    }

    @Test func deletingTakesItOutOfTheListAndForgetsItsItems() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        store.load("p1")
        await store.settle()

        await store.delete("p1")
        #expect(store.playlists.map(\.id) == ["p2"])
        #expect(store.details["p1"] == nil && store.error == nil)
        #expect(server.playlists.map(\.id) == ["p2"])
    }

    @Test func addingAppendsOrInsertsAndShowsThePlaylistAsItNowIs() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        let revision = store.revision

        await store.add(.init(trackId: "t9"), to: "p1")
        #expect(store.details["p1"]?.items.map(\.title) == ["Hunter", "Jóga", "Cocoon", "t9"])
        #expect(store.playlists.first { $0.id == "p1" }?.itemCount == 4)
        #expect(store.revision == revision + 1)
        #expect(server.stub.requests("POST /api/playlists/:id/items").last?.json == ["track_id": "t9"])

        await store.add(.init(episodeTrackId: "et1", position: 0), to: "p1")
        #expect(store.details["p1"]?.items.first?.title == "et1")
        #expect(
            server.stub.requests("POST /api/playlists/:id/items").last?.json == [
                "episode_track_id": "et1", "position": 0,
            ])
    }

    @Test func newPlaylistWithAnItemMakesItThenAdds() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)

        await store.create(name: "Morning", adding: .init(recordingId: "r5"))
        let created = try #require(store.playlists.first { $0.name == "Morning" })
        #expect(created.itemCount == 1)
        #expect(store.details[created.id]?.items.map(\.title) == ["r5"])
        #expect(server.stub.requests("POST /api/playlists/:id/items").first?.params["id"] == created.id)

        await store.create(name: "Empty", adding: nil)
        #expect(store.playlists.first { $0.name == "Empty" }?.itemCount == 0)
        #expect(server.stub.count("POST /api/playlists/:id/items") == 1)

        // The playlist is made; the item cannot go in.
        server.stub.on("POST /api/playlists/:id/items", json: #"{"detail": "no"}"#, status: .conflict)
        await store.create(name: "Third", adding: .init(recordingId: "r5"))
        #expect(store.playlists.contains { $0.name == "Third" })
        #expect(store.error == String(localized: "Couldn’t add to the playlist."))
    }

    @Test func removingTakesTheItemsOutAllOrNone() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        store.load("p1")
        await store.settle()

        await store.remove(["i1", "i3"], from: "p1")
        #expect(store.details["p1"]?.items.map(\.id) == ["i2"])
        #expect(store.playlists.first { $0.id == "p1" }?.itemCount == 1)
        let sent = try #require(server.stub.requests("DELETE /api/playlists/:id/items").last)
        #expect(sent.query.filter { $0.name == "item_id" }.map(\.value) == ["i1", "i3"])

        // One not in the playlist: nothing is removed.
        await store.remove(["i2", "i9"], from: "p1")
        #expect(store.error == String(localized: "Couldn’t remove from the playlist."))
        #expect(store.details["p1"]?.items.map(\.id) == ["i2"])
    }

    @Test func removingNothingAsksNothing() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        let revision = store.revision
        let asked = server.stub.requests.count

        await store.remove([], from: "p1")
        #expect(server.stub.requests.count == asked)
        #expect(store.error == nil && store.revision == revision + 1)
    }

    @Test func movingShowsTheNewOrderAndSendsIt() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        store.load("p1")
        await store.settle()

        await store.move(in: "p1", from: [0], to: 3)
        #expect(store.details["p1"]?.items.map(\.id) == ["i2", "i3", "i1"])
        #expect(
            server.stub.requests("PUT /api/playlists/:id/items/order").last?.json == ["item_ids": ["i2", "i3", "i1"]])
        #expect(server.playlists.first?.items.map(\.id) == ["i2", "i3", "i1"])
        #expect(store.error == nil)
    }

    @Test func aRefusedMoveSaysSoAndShowsTheServersOrderAgain() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        store.load("p1")
        await store.settle()
        server.stub.on("PUT /api/playlists/:id/items/order", json: #"{"detail": "changed"}"#, status: .conflict)

        await store.move(in: "p1", from: [2], to: 0)
        #expect(store.error == String(localized: "Couldn’t reorder the playlist."))
        await store.settle()
        #expect(store.details["p1"]?.items.map(\.id) == ["i1", "i2", "i3"])
        #expect(server.stub.count("/api/playlists/:id") == 2)  // read again
    }

    /// Unreachable: the reload cannot help, the order from before the move comes back.
    @Test func aMoveThatCannotBeSentShowsTheOrderFromBeforeAgain() async throws {
        let server = playlistServer()
        let connection = await stubConnection(server.stub)
        let store = PlaylistStore(connection: connection)
        store.load("p1")
        await store.settle()
        server.stub.on("PUT /api/playlists/:id/items/order") { _ in throw URLError(.cannotConnectToHost) }
        server.stub.on("/api/playlists/:id") { _ in throw URLError(.cannotConnectToHost) }

        await store.move(in: "p1", from: [2], to: 0)
        #expect(store.error == String(localized: "Couldn’t reorder the playlist."))
        await store.settle()
        #expect(store.details["p1"]?.items.map(\.id) == ["i1", "i2", "i3"])
        #expect(server.playlists.first?.items.map(\.id) == ["i1", "i2", "i3"])
        #expect(!connection.isConnected)
    }

    @Test func movingInAPlaylistNotLoadedDoesNothing() async throws {
        let server = playlistServer()
        let store = await loadedStore(server)
        let asked = server.stub.requests.count
        let revision = store.revision

        await store.move(in: "p1", from: [0], to: 2)
        #expect(server.stub.requests.count == asked && store.revision == revision)
        #expect(store.details["p1"] == nil)
    }

    @Test func thePlaylistsHoldingARecordingAreAskedForWithItsItems() async throws {
        let server = playlistServer()
        server.edit { $0[1].items = [("i7", "r1"), ("i8", "r1")] }
        let connection = await stubConnection(server.stub)
        let store = PlaylistStore(connection: connection)

        let found = try #require(await store.playlists(containing: "r1"))
        #expect(found.map(\.id) == ["p2"] && found.first?.matchingItemIds == ["i7", "i8"])
        #expect(server.stub.requests("/api/playlists").last?.query("recording_id") == "r1")
        #expect(store.playlists.isEmpty)  // the list is not touched

        server.stub.on("/api/playlists") { _ in throw URLError(.cannotConnectToHost) }
        #expect(await store.playlists(containing: "r1") == nil)
        #expect(!connection.isConnected)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct PlaylistBrowserTests {
    /// A browser on a fresh window history whose clock the test moves.
    private final class Fixture {
        let server = playlistServer()
        var now = ContinuousClock.now
        var navigation: WindowNavigation!
        var browser: PlaylistBrowser!
        var store: PlaylistStore { browser.store }

        init() async {
            navigation = WindowNavigation(clock: { [unowned self] in now })
            let store = await loadedStore(server)
            browser = PlaylistBrowser(store: store, navigation: navigation)
        }

        /// Lets more than the coalescing interval pass.
        func later() { now += .seconds(2) }
    }

    @Test func selectingAPlaylistShowsItAndLoadsItsItems() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        #expect(f.navigation.location.section == .playlists)
        #expect(f.browser.location == PlaylistLocation(playlistID: "p1"))
        #expect(f.browser.playlist == nil)  // not yet loaded
        await f.store.settle()
        #expect(f.browser.playlist?.items.map(\.id) == ["i1", "i2", "i3"])

        // The same again: no entry, no load.
        let loads = f.server.stub.count("/api/playlists/:id")
        f.browser.select(playlist: "p1")
        await f.store.settle()
        #expect(f.server.stub.count("/api/playlists/:id") == loads)
    }

    @Test func selectionsAreRecordedAndBackShowsTheLastPlaylistAgain() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        f.later()
        f.browser.select(playlist: "p2")
        await f.store.settle()
        #expect(f.browser.playlist?.id == "p2")

        f.navigation.goBack()
        #expect(f.browser.location.playlistID == "p1")
        await f.store.settle()
        #expect(f.browser.playlist?.id == "p1")
        #expect(f.server.stub.count("/api/playlists/:id") == 3)  // p1 is read again
        f.navigation.goForward()
        #expect(f.browser.location.playlistID == "p2")
    }

    @Test func quickSelectionsAreOneEntryButNavigatingIsAlwaysOne() async throws {
        let f = await Fixture()
        f.navigation.show(section: .playlists)
        f.browser.select(playlist: "p1")
        f.browser.select(playlist: "p2")  // within the coalescing interval
        f.navigation.goBack()
        #expect(f.navigation.location.section == .playlists && f.browser.location.playlistID == nil)

        f.browser.select(playlist: "p1")
        f.browser.navigate(to: "p2")
        f.navigation.goBack()
        #expect(f.browser.location.playlistID == "p1")
    }

    @Test func selectingAnItemChangesTheEntryAndAnotherPlaylistClearsIt() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        await f.store.settle()
        f.browser.select(item: "i2")
        #expect(f.browser.location == PlaylistLocation(playlistID: "p1", itemID: "i2"))
        f.navigation.goBack()
        #expect(f.browser.location.playlistID == nil)  // the item was no entry of its own
        f.navigation.goForward()
        #expect(f.browser.location.itemID == "i2")

        f.later()
        f.browser.select(playlist: "p2")
        #expect(f.browser.location == PlaylistLocation(playlistID: "p2"))
    }

    @Test func playingHandsTheLoadedPlaylistAndItemToThePlayer() async throws {
        let f = await Fixture()
        var played: [(String, String?)] = []
        f.browser.onPlay = { played.append(($0.id, $1)) }
        f.browser.play()
        f.browser.select(playlist: "p1")
        f.browser.play(from: "i2")  // not loaded yet: nothing
        #expect(played.isEmpty)
        await f.store.settle()
        f.browser.play(from: "i2")
        f.browser.play()
        #expect(played.map(\.0) == ["p1", "p1"] && played.map(\.1) == ["i2", nil])
    }

    @Test func reloadReadsTheListAndTheSelectedPlaylist() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        await f.store.settle()
        f.server.edit { playlists in
            playlists[0].items.removeFirst()
            playlists.append(Playlist(id: "p3", name: "Zed"))
        }
        f.browser.reload()
        await f.store.settle()
        #expect(f.store.playlists.map(\.id) == ["p2", "p1", "p3"])
        #expect(f.browser.playlist?.items.map(\.id) == ["i2", "i3"])
    }

    /// What the view does on Delete…: the selection goes first, then the playlist.
    @Test func deletingTheSelectedPlaylistLeavesNothingSelected() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        await f.store.settle()
        f.later()
        f.browser.select(playlist: nil)
        await f.store.delete("p1")
        #expect(f.browser.location.playlistID == nil && f.browser.playlist == nil)
        #expect(f.store.playlists.map(\.id) == ["p2"])
    }

    /// Another window showing the playlist lets it go when the list changes (what the
    /// window does on a change of the app's list), staying in the view it shows.
    @Test func aPlaylistDeletedInAnotherWindowIsLetGoThere() async throws {
        let f = await Fixture()
        let other = PlaylistBrowser(store: f.store, navigation: WindowNavigation())
        other.select(playlist: "p1")
        await f.store.settle()
        other.select(item: "i2")
        other.navigation.show(section: .library)

        f.browser.select(playlist: "p1")
        f.later()
        f.browser.select(playlist: nil)
        await f.store.delete("p1")
        other.listChanged()
        #expect(other.location == PlaylistLocation() && other.playlist == nil)
        #expect(other.navigation.location.section == .library)

        // A playlist still in the list stays selected.
        other.select(playlist: "p2")
        other.listChanged()
        #expect(other.location.playlistID == "p2")
    }

    /// One gone on the server (another app) is let go once a reload lists it no more.
    @Test func aPlaylistGoneOnTheServerIsLetGoAfterAReload() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        await f.store.settle()
        f.server.edit { $0.removeAll { $0.id == "p1" } }
        f.store.reload()
        await f.store.settle()
        f.browser.listChanged()
        #expect(f.browser.location.playlistID == nil)
    }

    /// What the view does on Remove from Playlist: the item selection goes, the playlist stays.
    @Test func removingTheSelectedItemKeepsThePlaylistSelected() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        await f.store.settle()
        f.browser.select(item: "i2")
        f.browser.select(item: nil)
        await f.store.remove(["i2"], from: "p1")
        #expect(f.browser.location == PlaylistLocation(playlistID: "p1"))
        #expect(f.browser.playlist?.items.map(\.id) == ["i1", "i3"])
    }

    @Test func changesToTheSelectedPlaylistShowAtOnce() async throws {
        let f = await Fixture()
        f.browser.select(playlist: "p1")
        await f.store.settle()
        f.browser.select(item: "i1")

        await f.store.rename("p1", to: "Afternoon")
        await f.store.add(.init(trackId: "t9"), to: "p1")
        await f.store.move(in: "p1", from: [0], to: 4)
        #expect(f.browser.playlist?.name == "Afternoon")
        #expect(f.browser.playlist?.items.map(\.title) == ["Jóga", "Cocoon", "t9", "Hunter"])
        #expect(f.browser.location == PlaylistLocation(playlistID: "p1", itemID: "i1"))
    }

    /// The Playlists view's "+": the new playlist is shown, a menu's "New Playlist…" stays put.
    @Test func aNewPlaylistFromTheViewIsShown() async throws {
        let server = playlistServer()
        let connection = await stubConnection(server.stub)
        let store = await loadedStore(server)
        let window = WindowModel(
            connection: connection,
            player: Player(connection: connection, engine: StubEngine(), tickInterval: .seconds(3600)),
            playlists: store, imports: ImportStore(connection: connection))
        let browser = window.playlistBrowser

        window.answer(PlaylistNamePrompt(purpose: .create(adding: .init(recordingId: "r5"))), name: "From a menu")
        for _ in 0..<100 where !store.playlists.contains(where: { $0.itemCount == 1 }) {
            try await Task.sleep(for: .milliseconds(10))
        }
        #expect(store.playlists.contains { $0.name == "From a menu" && $0.itemCount == 1 })
        #expect(browser.location.playlistID == nil)

        window.answer(PlaylistNamePrompt(purpose: .create(adding: nil)), name: "Morning")
        for _ in 0..<100 where browser.location.playlistID == nil { try await Task.sleep(for: .milliseconds(10)) }
        let created = try #require(store.playlists.first { $0.name == "Morning" })
        #expect(browser.location == PlaylistLocation(playlistID: created.id))
        #expect(window.navigation.location.section == .playlists)
        await store.settle()
        #expect(browser.playlist?.id == created.id)
    }
}
