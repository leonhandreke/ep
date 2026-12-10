import EPAPI
import Foundation
import HTTPTypes
import Synchronization
import Testing

@testable import EP

nonisolated enum MusicBrainzFixtures {
    static let releaseMBID = "f0000000-0000-0000-0000-000000000001"
    static let recordingMBID = "e0000000-0000-0000-0000-000000000001"
    static let looseMBID = "e0000000-0000-0000-0000-000000000002"
    static let secondMBID = "e0000000-0000-0000-0000-000000000003"

    static let releaseHits = """
        [{"type": "release", "mbid": "\(releaseMBID)", "title": "Promises", "artist_credit": "Floating Points, Pharoah Sanders & The London Symphony Orchestra",
          "disambiguation": "", "date": "2021-03-26", "score": 100,
          "cover_url": "https://coverartarchive.org/release-group/g/front-250", "release_type": "Album",
          "country": "XW", "track_count": 9, "library_id": null},
         {"type": "release", "mbid": "f0000000-0000-0000-0000-000000000002", "title": "Promises", "artist_credit": "Floating Points",
          "disambiguation": "vinyl", "date": "2021", "score": 90,
          "cover_url": null, "release_type": "Album", "country": "GB", "track_count": 1, "library_id": "g1"}]
        """

    static let entity = """
        {"type": "release_group", "id": "g9", "mbid": null, "title": "Promises", "subtitle": null, "cover_url": null,
         "release_group_type": "album", "date": "2021", "length_ms": null, "release_group_title": null,
         "link_ref": "a0000000-0000-0000-0000-000000000009", "link": "[[release_group:a0000000-0000-0000-0000-000000000009|Promises]]"}
        """

    static let trackHits = """
        [{"mbid": "\(recordingMBID)", "title": "Movement 1", "artist_credit": "Floating Points, Pharoah Sanders & The London Symphony Orchestra",
          "disambiguation": "", "length_ms": 386000, "score": 100, "release_count": 4, "listener_count": 107000, "library_recording_id": null,
          "release": {"mbid": "\(releaseMBID)", "title": "Promises", "artist_credit": "Floating Points", "date": "2021-03-26",
                      "country": "XW", "release_group_mbid": null, "release_type": "Album", "track_count": 9,
                      "cover_url": "https://coverartarchive.org/release-group/g/front-250", "library_release_group_id": "g1"}},
         {"mbid": "\(looseMBID)", "title": "Movement 1 (live)", "artist_credit": "Pharoah Sanders",
          "disambiguation": "", "length_ms": null, "score": 80, "release_count": 0, "listener_count": null, "library_recording_id": null,
          "release": null},
         {"mbid": "\(secondMBID)", "title": "Movement 2", "artist_credit": "Floating Points, Pharoah Sanders & The London Symphony Orchestra",
          "disambiguation": "", "length_ms": 154000, "score": 90, "release_count": 4, "listener_count": 0, "library_recording_id": null,
          "release": {"mbid": "\(releaseMBID)", "title": "Promises", "artist_credit": "Floating Points", "date": "2021-03-26",
                      "country": "XW", "release_group_mbid": null, "release_type": "Album", "track_count": 9,
                      "cover_url": null, "library_release_group_id": null}}]
        """
}

private typealias M = MusicBrainzFixtures

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct MusicBrainzAlbumTests {
    @Test func searchesReleasesAndAddsTheChosenOne() async throws {
        let stub = StubServer([
            "/api/server": Fixtures.server, "/api/musicbrainz/search": M.releaseHits,
            "POST /api/musicbrainz/import": M.entity,
        ])
        let search = MusicBrainzSearch(query: " promises ", type: .release, connection: await stubConnection(stub))
        await search.search()
        let asked = try #require(stub.requests("/api/musicbrainz/search").last)
        #expect(asked.query("type") == "release" && asked.query("q") == "promises")
        #expect(search.hits.count == 2)
        let first = search.hits[0]
        #expect(first.coverUrl == "https://coverartarchive.org/release-group/g/front-250")
        #expect(first.releaseDetails == "2021 · Album · XW · 9 tracks")
        #expect(first.libraryId == nil && search.hits[1].libraryId == "g1")
        #expect(search.hits[1].releaseDetails == "2021 · Album · GB · 1 track")

        let created = try #require(await search.add(first))
        #expect(created.ref == EntityRef(type: .releaseGroup, id: "g9"))
        #expect(
            stub.requests("POST /api/musicbrainz/import").last?.json == ["type": "release", "mbid": M.releaseMBID])
        #expect(search.error == nil)
    }

    @Test func anAlbumFromAnotherReleaseSaysSo() async throws {
        let stub = StubServer([
            "/api/server": (.ok, Fixtures.server), "/api/musicbrainz/search": (.ok, M.releaseHits),
            "POST /api/musicbrainz/import": (.conflict, #"{"detail": "release group … is already imported"}"#),
        ])
        let search = MusicBrainzSearch(query: "promises", type: .release, connection: await stubConnection(stub))
        await search.search()
        #expect(await search.add(search.hits[0]) == nil)
        #expect(search.error == String(localized: "The library has this album from another release already."))

        stub.on("POST /api/musicbrainz/import", json: #"{"detail": "down"}"#, status: .badGateway)
        #expect(await search.add(search.hits[0]) == nil)
        #expect(search.error == String(localized: "MusicBrainz isn’t answering. Try again in a moment."))
    }
}

@MainActor
@Test func trackHitsSayHowManyListened() throws {
    let hits = try JSONDecoder().decode(
        [Components.Schemas.MusicBrainzTrackHitRead].self, from: Data(M.trackHits.utf8))
    // Nobody, or ListenBrainz not answering: the artist alone.
    #expect(
        hits.map(\.artistDetails) == [
            "Floating Points, Pharoah Sanders & The London Symphony Orchestra · 107K listeners",
            "Pharoah Sanders",
            "Floating Points, Pharoah Sanders & The London Symphony Orchestra",
        ])
    #expect(MusicBrainzFormat.listeners(1) == "1 listener")
    #expect(MusicBrainzFormat.listeners(595) == "595 listeners")
}

@Suite(.timeLimit(.minutes(1)))
struct PlaylistTrackSearchTests {
    /// "Night drive" (p1, one item) on a server that also searches MusicBrainz tracks and
    /// adds them (the item's title is the recording MBID).
    private func setUp() async -> (PlaylistServer, PlaylistStore, PlaylistTrackSearch) {
        let server = PlaylistServer([.init(id: "p1", name: "Night drive", items: [("i1", "Hunter")])])
        server.stub.on("/api/musicbrainz/tracks", json: M.trackHits)
        server.stub.on("POST /api/playlists/:id/items/musicbrainz") { [weak server] request in
            guard let server else { return .notFound }
            let recording = request.json?["recording_mbid"] as? String ?? ""
            server.edit { $0[0].items.append(("i-mb", recording)) }
            return .json(PlaylistServer.detail(server.playlists[0]), status: .created)
        }
        let connection = await stubConnection(server.stub)
        let store = PlaylistStore(connection: connection)
        store.reload()
        await store.settle()
        return (server, store, PlaylistTrackSearch(playlistID: "p1", playlists: store, connection: connection))
    }

    @Test func searchesOnlyWhenThereIsText() async throws {
        let (server, _, search) = await setUp()
        search.query = "   "
        await search.search()
        #expect(server.stub.count("/api/musicbrainz/tracks") == 0)

        search.query = "movement 1 pharoah sanders "
        await search.search()
        #expect(server.stub.requests("/api/musicbrainz/tracks").last?.query("q") == "movement 1 pharoah sanders")
        #expect(search.searched == "movement 1 pharoah sanders")
        #expect(search.hits.map(\.title) == ["Movement 1", "Movement 1 (live)", "Movement 2"])
        #expect(search.hits[0].release?.details == "Promises · 2021 · Album")
        #expect(search.hits[0].libraryHint == String(localized: "Album in library"))
        #expect(search.hits[1].libraryHint == nil)
    }

    @Test func addingPutsTheTrackInThePlaylistAndTheSheetStaysForMore() async throws {
        let (server, store, search) = await setUp()
        search.query = "movement 1"
        await search.search()
        let hit = search.hits[0]
        #expect(search.canAdd(hit))
        let revision = store.revision

        #expect(await search.add(hit))
        #expect(search.states[hit.mbid] == .added)
        let sent = try #require(server.stub.requests("POST /api/playlists/:id/items/musicbrainz").last)
        #expect(sent.params["id"] == "p1")
        #expect(sent.json == ["recording_mbid": M.recordingMBID, "release_mbid": M.releaseMBID])
        #expect(store.details["p1"]?.items.map(\.title) == ["Hunter", M.recordingMBID])
        #expect(store.playlists.first { $0.id == "p1" }?.itemCount == 2)
        #expect(store.revision == revision + 1 && store.error == nil)
        #expect(search.canAdd(hit))  // again, if wanted
    }

    @Test func aTrackOnNoReleaseCannotBeAdded() async throws {
        let (server, _, search) = await setUp()
        search.query = "movement 1"
        await search.search()
        let loose = search.hits[1]
        #expect(!search.canAdd(loose))
        #expect(await search.add(loose) == false)
        #expect(search.states[loose.mbid] == nil)
        #expect(server.stub.count("POST /api/playlists/:id/items/musicbrainz") == 0)
    }

    /// Two tracks of one album must not add it twice at once: the second waits; the same
    /// track again while it is on its way is refused.
    @Test func addsRunOneAfterAnother() async throws {
        let (server, store, search) = await setUp()
        search.query = "movement"
        await search.search()
        let (first, second) = (search.hits[0], search.hits[2])
        // The server holds the first add until the test lets it go.
        let gate = DispatchSemaphore(value: 0)
        let held = Mutex(true)
        server.stub.on("POST /api/playlists/:id/items/musicbrainz") { [weak server] request in
            if held.withLock({ $0 }) { gate.wait() }
            guard let server else { return .notFound }
            let recording = request.json?["recording_mbid"] as? String ?? ""
            server.edit { $0[0].items.append(("i-\(recording)", recording)) }
            return .json(PlaylistServer.detail(server.playlists[0]), status: .created)
        }

        let adding = Task { await search.add(first) }
        while search.states[first.mbid] != .adding { await Task.yield() }
        #expect(!search.canAdd(first))
        #expect(await search.add(first) == false)
        let waiting = Task { await search.add(second) }
        while search.states[second.mbid] != .waiting { await Task.yield() }
        #expect(server.stub.count("POST /api/playlists/:id/items/musicbrainz") == 1)

        held.withLock { $0 = false }
        gate.signal()
        let added = (await adding.value, await waiting.value)
        #expect(added == (true, true))
        let sent = server.stub.requests("POST /api/playlists/:id/items/musicbrainz")
        #expect(sent.compactMap { $0.json?["recording_mbid"] as? String } == [M.recordingMBID, M.secondMBID])
        #expect(store.details["p1"]?.items.map(\.title) == ["Hunter", M.recordingMBID, M.secondMBID])
    }

    @Test func aRefusedAddSaysWhyByItsRow() async throws {
        let (server, store, search) = await setUp()
        search.query = "movement 1"
        await search.search()
        let hit = search.hits[0]
        server.stub.on("POST /api/playlists/:id/items/musicbrainz", json: #"{"detail": "conflict"}"#, status: .conflict)
        #expect(await search.add(hit) == false)
        #expect(
            search.states[hit.mbid]
                == .failed(String(localized: "The library has this album from another release, without this track.")))
        #expect(store.error == nil)
        #expect(search.canAdd(hit))  // Retry

        server.stub.on("POST /api/playlists/:id/items/musicbrainz", json: #"{"detail": "down"}"#, status: .badGateway)
        #expect(await search.add(hit) == false)
        #expect(
            search.states[hit.mbid] == .failed(String(localized: "MusicBrainz isn’t answering. Try again in a moment."))
        )
    }

    @Test func aFailedSearchSaysSo() async throws {
        let (server, _, search) = await setUp()
        search.query = "movement 1"
        await search.search()
        server.stub.on("/api/musicbrainz/tracks", json: #"{"detail": "down"}"#, status: .badGateway)
        await search.search()
        #expect(search.hits.isEmpty)
        #expect(search.error == String(localized: "MusicBrainz isn’t answering. Try again in a moment."))
    }
}
