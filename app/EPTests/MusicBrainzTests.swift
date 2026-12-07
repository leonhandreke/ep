import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

nonisolated enum MusicBrainzFixtures {
    static let releaseMBID = "f0000000-0000-0000-0000-000000000001"
    static let recordingMBID = "e0000000-0000-0000-0000-000000000001"
    static let looseMBID = "e0000000-0000-0000-0000-000000000002"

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
          "disambiguation": "", "length_ms": 386000, "score": 100, "release_count": 4, "library_recording_id": null,
          "release": {"mbid": "\(releaseMBID)", "title": "Promises", "artist_credit": "Floating Points", "date": "2021-03-26",
                      "country": "XW", "release_group_mbid": null, "release_type": "Album", "track_count": 9,
                      "cover_url": "https://coverartarchive.org/release-group/g/front-250", "library_release_group_id": "g1"}},
         {"mbid": "\(looseMBID)", "title": "Movement 1 (live)", "artist_credit": "Pharoah Sanders",
          "disambiguation": "", "length_ms": null, "score": 80, "release_count": 0, "library_recording_id": null,
          "release": null}]
        """
}

private typealias M = MusicBrainzFixtures

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct MusicBrainzAlbumTests {
    @Test func searchesReleasesAndAddsTheChosenOne() async throws {
        let stub = StubServer([
            "/server": Fixtures.server, "/musicbrainz/search": M.releaseHits, "POST /musicbrainz/import": M.entity,
        ])
        let search = MusicBrainzSearch(query: " promises ", type: .release, connection: await stubConnection(stub))
        await search.search()
        let asked = try #require(stub.requests("/musicbrainz/search").last)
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
            stub.requests("POST /musicbrainz/import").last?.json == ["type": "release", "mbid": M.releaseMBID])
        #expect(search.error == nil)
    }

    @Test func anAlbumFromAnotherReleaseSaysSo() async throws {
        let stub = StubServer([
            "/server": (.ok, Fixtures.server), "/musicbrainz/search": (.ok, M.releaseHits),
            "POST /musicbrainz/import": (.conflict, #"{"detail": "release group … is already imported"}"#),
        ])
        let search = MusicBrainzSearch(query: "promises", type: .release, connection: await stubConnection(stub))
        await search.search()
        #expect(await search.add(search.hits[0]) == nil)
        #expect(search.error == String(localized: "The library has this album from another release already."))

        stub.on("POST /musicbrainz/import", json: #"{"detail": "down"}"#, status: .badGateway)
        #expect(await search.add(search.hits[0]) == nil)
        #expect(search.error == String(localized: "MusicBrainz isn’t answering. Try again in a moment."))
    }
}
