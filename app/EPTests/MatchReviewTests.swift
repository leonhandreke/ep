import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

/// JSON for the match review queue.
nonisolated enum MatchReviewFixtures {
    static func candidate(_ id: String, _ title: String, reason: String = "duration", addable: Bool = true) -> String {
        #"{"id": "\#(id)", "recording_mbid": "m-\#(id)", "recording_id": null, "track_id": null, "title": "\#(title)", "artist_credit": "Area", "length_ms": 226600, "release_mbid": null, "release_title": "Fragments of the Morning", "release_type": "Album", "release_date": "1990", "release_addable": \#(addable), "reason": "\#(reason)", "reason_detail": "3:47 long, played about 1:00", "found_by": "search by title and artist", "score": 100.0}"#
    }

    static func entry(_ id: String, title: String = "Green Light", candidates: [String]) -> String {
        #"{"episode_track_id": "\#(id)", "position": 2, "artist_text": "Area", "title_text": "\#(title)", "start_ms": 430000, "end_ms": 490000, "offset_is_estimate": false, "recording": null, "episode": \#(RadioFixtures.episode("e1", "Episode", show: "s1")), "show": \#(RadioFixtures.show("s1", "Late Night Tapes")), "playback": \#(RadioFixtures.playback), "musicbrainz_lookup": "rejected", "musicbrainz_lookup_detail": "3 lookups", "candidates": [\#(candidates.joined(separator: ","))]}"#
    }

    static let queue =
        "[\(entry("t1", candidates: [candidate("c1", "Green Light"), candidate("c2", "Green Light (live)", reason: "unsure", addable: false)])),"
        + "\(entry("t2", title: "Movement 1", candidates: [candidate("c3", "Movement 1")]))]"
}

private typealias M = MatchReviewFixtures

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct MatchReviewModelTests {
    private func model(_ server: StubServer) async -> MatchReviewModel {
        server.on("/api/server", json: Fixtures.server)
        server.on("/api/match-review", json: M.queue)
        let model = MatchReviewModel(connection: await stubConnection(server))
        await model.load()
        return model
    }

    @Test func loadsTheQueueAndSelectsTheFirstEntry() async throws {
        let model = await model(StubServer())
        #expect(model.phase == .ready && model.total == 2)
        let entry = try #require(model.selected)
        #expect(entry.episodeTrackId == "t1")
        #expect(model.choice(for: entry)?.id == "c1")
        #expect(entry.candidates[1].releaseLine == "Fragments of the Morning · Album · 1990 (not added)")
        #expect(entry.time == "7:10")
    }

    @Test func returnAcceptsTheChosenCandidateAndMovesOn() async throws {
        let server = StubServer()
        server.on("POST /api/match-review/:id", json: M.entry("t1", candidates: []))
        let model = await model(server)
        var decisions: [Components.Schemas.MatchReviewAction] = []
        model.onDecision = { decisions.append($0) }
        #expect(model.press("2"))
        #expect(model.press("a"))  // the recording only
        await model.accept()

        let sent = try #require(server.requests("POST /api/match-review/:id").last?.json)
        #expect(sent["action"] as? String == "accept")
        #expect(sent["candidate_id"] as? String == "c2")
        #expect(sent["album"] as? Bool == false)
        #expect(model.entries.map(\.episodeTrackId) == ["t2"] && model.selectedID == "t2")
        #expect(model.total == 1 && decisions == [.accept])
    }

    @Test func noneOfTheseRejectsThemAll() async throws {
        let server = StubServer()
        server.on("POST /api/match-review/:id", json: M.entry("t1", candidates: []))
        let model = await model(server)
        await model.reject()
        let request = try #require(server.requests("POST /api/match-review/:id").last)
        #expect(request.params["id"] == "t1" && request.json?["action"] as? String == "reject")
        #expect(model.entries.count == 1)
    }

    @Test func aSearchShowsItsHitsFirst() async throws {
        let server = StubServer()
        let searched = M.entry(
            "t1", candidates: [M.candidate("c9", "Green Light", reason: "searched"), M.candidate("c1", "Green Light")])
        server.on("POST /api/match-review/:id", json: searched)
        let model = await model(server)
        await model.search("  area green light ")
        let sent = try #require(server.requests("POST /api/match-review/:id").last?.json)
        #expect(sent["action"] as? String == "search" && sent["query"] as? String == "area green light")
        let entry = try #require(model.selected)
        #expect(entry.candidates.map(\.id) == ["c9", "c1"] && model.choice(for: entry)?.id == "c9")
        #expect(entry.candidates[0].reason == .searched && model.error == nil)
    }

    @Test func aConflictKeepsTheEntryAndSaysWhy() async throws {
        let server = StubServer()
        server.on(
            "POST /api/match-review/:id", json: #"{"detail": "album 'Blue' not added: conflict"}"#, status: .conflict)
        let model = await model(server)
        await model.accept()
        #expect(model.entries.count == 2 && model.error == "album 'Blue' not added: conflict")
    }

    /// A reason a newer server adds (the other-pressing work) decodes.
    @Test func anUnknownReasonDecodes() async throws {
        let server = StubServer()
        server.on("/api/server", json: Fixtures.server)
        server.on(
            "/api/match-review", json: "[\(M.entry("t1", candidates: [M.candidate("c1", "X", reason: "new_kind")]))]")
        let model = MatchReviewModel(connection: await stubConnection(server))
        await model.load()
        #expect(model.selected?.candidates.first?.reason.known == nil)
        #expect(model.selected?.candidates.first?.reason.rawValue == "new_kind")
    }
}
