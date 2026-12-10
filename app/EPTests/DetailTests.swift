import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

/// JSON for the detail-panel reads.
nonisolated enum DetailFixtures {
    static let stamp = LibraryFixtures.stamp

    static func entity(_ type: String, _ id: String, _ title: String, subtitle: String? = nil) -> String {
        let subtitle = subtitle.map { "\"\($0)\"" } ?? "null"
        return
            #"{"type": "\#(type)", "id": "\#(id)", "mbid": null, "title": "\#(title)", "subtitle": \#(subtitle), "cover_url": null, "release_group_type": null, "date": null, "length_ms": null, "release_group_title": null, "link_ref": "\#(id)", "link": "[[\#(type):\#(id)|\#(title)]]"}"#
    }

    static func note(_ type: String, _ id: String, body: String = "", updatedAt: String? = nil, links: String = "")
        -> String
    {
        let updated = updatedAt.map { "\"\($0)\"" } ?? "null"
        let body = String(data: try! JSONEncoder().encode(body), encoding: .utf8)!
        return
            #"{"entity_type": "\#(type)", "entity_id": "\#(id)", "body": \#(body), "updated_at": \#(updated), "links": [\#(links)]}"#
    }

    static func tag(_ id: String, _ name: String, count: Int) -> String {
        #"{"id": "\#(id)", "name": "\#(name)", "count": \#(count)}"#
    }

    static func appearance(estimated: Bool, startMS: Int?) -> String {
        let show =
            #"{"id": "s1", \#(stamp), "station": "nts", "slug": "late", "name": "Late Night Tapes", "description": "", "image_url": null, "link": "l"}"#
        let episode =
            #"{"id": "e1", \#(stamp), "show_id": "s1", "slug": "e", "name": "Homage", "description": "", "broadcast_at": "2025-03-14T22:00:00.000Z", "location": null, "url": "https://x", "source_id": null, "image_url": null, "link": "l"}"#
        let recording = LibraryFixtures.recording(
            "r1", "Jóga", credit: LibraryFixtures.credit("c1", "Björk", artists: ["a1"]))
        let start = startMS.map(String.init) ?? "null"
        let playback =
            startMS == nil
            ? "null"
            : #"{"source_id": "x", "file_source_id": "f", "start_ms": \#(start), "end_ms": null, "file_duration_ms": null, "media_type": "audio/ogg", "codec": "opus", "stream_url": "/api/sources/f/stream"}"#
        return
            #"{"episode_track_id": "rt1", "position": 7, "start_ms": \#(start), "end_ms": null, "offset_is_estimate": \#(estimated), "recording": \#(recording), "episode": \#(episode), "show": \#(show), "playback": \#(playback)}"#
    }

    /// Björk's details: a note, one tag, a backlink with a snippet whose link comes after
    /// a non-BMP character, and an estimated radio appearance.
    static let artistDetails = """
        {"entity": \(entity("artist", "a1", "Björk")),
         "note": \(note("artist", "a1", body: "Hello", updatedAt: "2026-11-01T12:00:00.000Z")),
         "tags": [\(tag("t1", "icelandic", count: 2))],
         "backlinks": [{"source": \(entity("release_group", "g1", "Homogenic")), "note_updated_at": "2026-11-01T12:00:00.000Z",
                        "snippets": [{"text": "🎻 with Björk here", "highlights": [{"start": 8, "end": 13}]}]}],
         "radio_appearances": [\(appearance(estimated: true, startMS: 4_360_000))]}
        """
}

private typealias D = DetailFixtures

@Suite(.timeLimit(.minutes(1)))
struct EntityDetailsTests {
    @Test func loadsNoteTagsBacklinksAndRadioAppearancesInOneRequest() async throws {
        let server = StubServer([
            "/api/server": (.ok, Fixtures.server), "/api/entity-details/artist/a1": (.ok, D.artistDetails),
        ])
        let details = EntityDetails(connection: await stubConnection(server))
        details.show(EntityRef(type: .artist, id: "a1"))
        #expect(details.phase == .loading)
        await details.settle()

        #expect(details.phase == .loaded)
        #expect(details.note?.text == "Hello")
        #expect(details.tags.map(\.name) == ["icelandic"])
        let backlink = try #require(details.backlinks.first)
        #expect(backlink.kind == "Album" && backlink.title == "Homogenic")
        // The highlight is in UTF-16 units: the violin counts 2.
        let snippet = try #require(backlink.snippets.first)
        #expect((snippet.text as NSString).substring(with: try #require(snippet.highlights.first)) == "Björk")
        let radio = try #require(details.radioAppearances.first)
        #expect(radio.position == "~1:12:40" && radio.isEstimated && radio.canPlay)
        #expect(radio.heading.hasPrefix("Late Night Tapes — "))
        #expect(server.requests.count == 2)
    }

    @Test func showingNothingClearsAndAFailureIsShown() async throws {
        let server = StubServer(["/api/server": (.ok, Fixtures.server)])
        let details = EntityDetails(connection: await stubConnection(server))
        details.show(EntityRef(type: .artist, id: "missing"))
        await details.settle()
        if case .failed = details.phase {} else { Issue.record("expected failed, got \(details.phase)") }
        details.show(nil)
        #expect(details.phase == .idle && details.note == nil)
    }

    @Test func addingAndRemovingATagShowTheServersList() async throws {
        let strings = D.tag("t2", "strings", count: 43)
        let server = StubServer([
            "/api/server": (.ok, Fixtures.server),
            "/api/entity-details/release_group/g1": (
                .ok,
                #"{"entity": \#(D.entity("release_group", "g1", "Homogenic")), "note": \#(D.note("release_group", "g1")), "tags": [], "backlinks": [], "radio_appearances": []}"#
            ),
            "POST /api/entity-tags/release_group/g1": (.ok, "[\(strings)]"),
            "DELETE /api/entity-tags/release_group/g1/t2": (.ok, "[]"),
        ])
        let details = EntityDetails(connection: await stubConnection(server))
        details.show(EntityRef(type: .releaseGroup, id: "g1"))
        await details.settle()

        details.addTag("  strings ")
        await details.settle()
        #expect(details.tags.map(\.count) == [43])
        let post = try #require(server.requests.first { $0.method == .post })
        let sent = try JSONSerialization.jsonObject(with: post.body ?? Data()) as? [String: String]
        #expect(sent == ["name": "strings"])

        details.removeTag(try #require(details.tags.first))
        await details.settle()
        #expect(details.tags.isEmpty)
        #expect(details.tagError == nil)
        // The removal's answer is the list: nothing is read again.
        let reads = server.requests.filter { $0.path.hasPrefix("/api/entity-tags") }
        #expect(reads.allSatisfy { $0.method != .get })
    }
}

@Suite(.timeLimit(.minutes(1)))
struct TagSuggestionsTests {
    @Test func suggestsOtherTagsThenCreateUnlessTheNameExists() async throws {
        let server = StubServer([
            "/api/server": (.ok, Fixtures.server),
            "/api/tags": (.ok, "[\(D.tag("t1", "string-quartet", count: 6)), \(D.tag("t2", "strings", count: 42))]"),
        ])
        let model = TagSuggestions(connection: await stubConnection(server), debounce: .zero)
        let has = try JSONDecoder().decode(
            Components.Schemas.TagRead.self, from: Data(D.tag("t1", "String-Quartet", count: 6).utf8))

        model.update("str", existing: [has])
        await model.settle()
        try #require(model.tags.count == 2, "\(server.requests.map(\.target))")
        #expect(model.rows == [.existing(model.tags[1]), .create("str")])
        #expect(model.chosenName == "strings")
        model.move(1)
        #expect(model.chosenName == "str")
        model.move(5)
        #expect(model.selection == 1)
        let path = try #require(server.requests.last?.target)
        #expect(path.contains("prefix=str") && path.contains("sort=count"))

        model.update("Strings", existing: [])
        await model.settle()
        #expect(!model.rows.contains(.create("Strings")))  // "strings" exists, ignoring case
    }
}

struct ServiceLinkTests {
    @Test func wikipediaNamesItsLanguageUnlessEnglish() {
        typealias Link = Components.Schemas.ServiceLinkRead
        #expect(Link(label: "de", service: .wikipedia, url: "https://de.wikipedia.org/x").title == "Wikipedia (de)")
        #expect(Link(label: "en", service: .wikipedia, url: "https://en.wikipedia.org/x").title == "Wikipedia")
        #expect(Link(service: .bandcamp, url: "https://x.bandcamp.com").title == "Bandcamp")
        #expect(Link(service: .musicbrainz, url: "https://musicbrainz.org/x").title == "MusicBrainz")
    }

    /// The panel adds LINKS only when there is something to show: none for an artist
    /// without links (no gap), the links once loaded, Retry on a 502.
    @Test func linksAreShownOnlyWhenThereAreSome() async throws {
        let server = StubServer([
            "/api/server": (.ok, Fixtures.server),
            "/api/artists/a1/links": (.ok, "[]"),
            "/api/artists/a2/links": (
                .ok, #"[{"service": "musicbrainz", "url": "https://musicbrainz.org/artist/x", "label": null}]"#
            ),
            "/api/release-groups/g1/links": (.badGateway, #"{"detail": "MusicBrainz is unreachable"}"#),
        ])
        let links = ServiceLinks(connection: await stubConnection(server))
        links.show(EntityRef(type: .artist, id: "a1"))
        await links.settle()
        #expect(!links.isShown)
        links.show(EntityRef(type: .artist, id: "a2"))
        await links.settle()
        #expect(
            links.isShown
                && links.phase == .loaded([.init(service: .musicbrainz, url: "https://musicbrainz.org/artist/x")]))
        links.show(EntityRef(type: .releaseGroup, id: "g1"))
        await links.settle()
        #expect(links.isShown && links.phase == .unreachable)
        links.show(EntityRef(type: .recording, id: "r1"))
        #expect(!links.isShown)
    }
}
