import EPAPI
import Foundation
import HTTPTypes
import Synchronization
import Testing

@testable import EP

nonisolated enum ImportFixtures {
    static func summary(
        queued: Int = 0, waiting: Int = 0, running: Int = 0, review: Int = 0, failed: Int = 0, fraction: String = "null"
    ) -> String {
        #"{"queued": \#(queued), "waiting_for_proxy": \#(waiting), "running": \#(running), "needs_review": \#(review), "failed": \#(failed), "running_fraction": \#(fraction), "watching": 2, "match_review": 0, "changed_at": "2026-11-17T21:00:0\#(queued + running + review + failed).000Z"}"#
    }

    static let created =
        #"{"artists": 1, "release_groups": 1, "recordings": 10, "tracks": 10, "sources": 10, "loose_recordings": 0}"#
    static let nothing =
        #"{"artists": 0, "release_groups": 0, "recordings": 0, "tracks": 0, "sources": 0, "loose_recordings": 0}"#

    /// A job summary's fields (without `log` and `proposal`).
    static func fields(
        _ id: String, state: String, title: String = "Treasure", actions: [String] = [], created: String = nothing,
        openIssues: Int = 0, error: String? = nil, input: String = "ep://incoming/Treasure", repository: String? = nil,
        createdEntities: String = "[]"
    ) -> String {
        let actions = actions.map { "\"\($0)\"" }.joined(separator: ",")
        let error = error.map { "\"\($0)\"" } ?? "null"
        let repository = repository.map { "\"\($0)\"" } ?? "null"
        return
            #""id": "\#(id)", "created_at": "2026-11-17T20:00:00.000Z", "updated_at": "2026-11-17T20:00:00.000Z", "kind": "folder", "input": "\#(input)", "link_kind": null, "repository": \#(repository), "state": "\#(state)", "progress": {"stage": null, "step": null, "done": 0, "total": null, "fraction": null}, "error": \#(error), "title": "\#(title)", "subtitle": "Cocteau Twins", "cover_url": null, "first_issue": null, "open_issues": \#(openIssues), "counts": {"tracks": 10, "failed": 0}, "created": \#(created), "created_entities": \#(createdEntities), "existing": null, "waiting_for": null, "actions": [\#(actions)]"#
    }

    static func job(_ id: String, state: String, created: String = nothing, actions: [String] = []) -> String {
        "{\(fields(id, state: state, actions: actions, created: created))}"
    }

    static func read(
        _ id: String, state: String, proposal: String = "null", actions: [String] = [], streamURLs: String = "{}"
    ) -> String {
        #"{\#(fields(id, state: state, actions: actions)), "log": [{"at": "2026-11-17T20:00:01.000Z", "level": "info", "message": "started"}], "proposal": \#(proposal), "stream_urls": \#(streamURLs)}"#
    }

    static func track(_ key: String, _ artist: String, _ title: String, start: Int) -> String {
        #"{"key": "\#(key)", "medium_key": "ep", "start_ms": \#(start), "end_ms": null, "disc": 1, "position": 1, "title": "\#(title)", "credit": [{"artist_key": "\#(artist)", "credited_name": "\#(artist)", "join_phrase": ""}], "length_ms": null, "isrcs": [], "external_ids": [], "mbid": null, "mb_track_id": null, "min_length_ms": null, "optional": true, "target": {"kind": "undecided"}}"#
    }

    static func issue(
        _ id: String, kind: String, subject: String, type: String = "track", candidates: [String] = [],
        choices: [String], answer: String = "null", message: String = "A question"
    ) -> String {
        let choices = choices.map { "\"\($0)\"" }.joined(separator: ",")
        return
            #"{"id": "\#(id)", "kind": "\#(kind)", "message": "\#(message)", "subject": {"type": "\#(type)", "key": "\#(subject)", "label": "\#(subject)"}, "candidates": [\#(candidates.joined(separator: ","))], "choices": [\#(choices)], "answer": \#(answer), "blocking": false}"#
    }

    static func candidate(_ id: String, _ title: String, score: Double, type: String = "recording") -> String {
        #"{"type": "\#(type)", "id": "\#(id)", "title": "\#(title)", "subtitle": "Björk", "detail": "4:15", "score": \#(score)}"#
    }

    /// An NTS episode: entry 1 asks "same recording?", entry 2 has metadata not found, the
    /// artist Arca has two candidates (entry 3), entry 4 was answered, entry 5 is matched.
    static let radioProposal: String = {
        let tracks = [
            track("ep#1", "Alice Coltrane", "Turiya", start: 602_000),
            track("ep#2", "Laurel Halo", "Unknown", start: 1_095_000),
            track("ep#3", "Arca", "Piel", start: 1_990_000),
            track("ep#4", "Jon Hassell", "Dreamworld", start: 3_520_000),
            track("ep#5", "Björk", "Jóga", start: 3_900_000).replacingOccurrences(
                of: #""target": {"kind": "undecided"}"#,
                with: #""target": {"kind": "existing", "id": "r9", "label": "Jóga"}"#),
        ]
        let starts = [602_000, 1_095_000, 1_990_000, 3_520_000, 3_900_000]
        let entries = (1...5).map { n in
            #"{"position": \#(n), "track_key": "ep#\#(n)", "artist_text": "x", "title_text": "y", "start_ms": \#(starts[n - 1]), "end_ms": null, "offset_is_estimate": \#(n == 4), "candidates": [], "rejected_mbids": []}"#
        }
        let issues = [
            issue(
                "uncertain_artist:Arca", kind: "uncertain_artist", subject: "Arca", type: "artist",
                candidates: [
                    candidate("a1", "Arca", score: 91, type: "artist"),
                    candidate("a2", "Arca", score: 64, type: "artist"),
                ],
                choices: ["pick_candidate", "create_new", "skip"]),
            issue(
                "uncertain_recording:ep#1", kind: "uncertain_recording", subject: "ep#1",
                candidates: [
                    candidate("r1", "Turiya & Ramakrishna", score: 82), candidate("r2", "Turiya (live)", score: 44),
                ],
                choices: ["pick_candidate", "create_new", "skip"]),
            issue(
                "metadata_not_found:ep#2", kind: "metadata_not_found", subject: "ep#2",
                choices: ["keep_as_entered", "skip"], message: "The station gave no title."),
            issue(
                "uncertain_recording:ep#4", kind: "uncertain_recording", subject: "ep#4",
                candidates: [candidate("r3", "Cocoon", score: 67)], choices: ["pick_candidate", "create_new", "skip"],
                answer: #"{"choice": "create_new", "candidate_id": null}"#),
        ]
        return
            #"{"media": [], "artists": [], "releases": [], "loose_tracks": [\#(tracks.joined(separator: ","))], "radio": {"show": {"station": "nts", "slug": "s", "name": "Late Night Tapes", "description": "", "image": null}, "episode": {"slug": "e", "name": "Turiya and friends", "description": "", "broadcast_at": null, "location": null, "url": "https://nts.live/x", "image": null, "genres": [], "moods": []}, "medium_key": "ep", "entries": [\#(entries.joined(separator: ","))], "library_covers": []}, "issues": [\#(issues.joined(separator: ","))]}"#
    }()

    /// A folder job whose one issue has a kind the app has no words for.
    static let failureProposal =
        #"{"media": [], "artists": [], "releases": [], "loose_tracks": [], "radio": null, "issues": [\#(issue("unexpected_response:x", kind: "unexpected_response", subject: "https://nts.live/x", type: "radio_episode", choices: ["retry"], message: "NTS answered in a shape EP does not understand."))]}"#
}

private typealias F = ImportFixtures

/// A server answering each route in turn from its list (the last answer repeats).
/// `GET /api/imports` is asked twice per load (`attention=true`, then `false`): both read the
/// "/api/imports" answers in turn, each keeping the jobs of its half.
nonisolated func sequenced(_ answers: [String: [(HTTPResponse.Status, String)]]) -> StubServer {
    let server = StubServer()
    for (route, replies) in answers where route != "/api/imports" { server.on(route, replies: replies) }
    guard let imports = answers["/api/imports"] else { return server }
    let replies = imports.map { StubServer.Response.json($1, status: $0) }
    let other = StubServer.Replies(replies), attentionHalf = StubServer.Replies(replies)
    return server.on("/api/imports") { request in
        let attention = request.query("attention").map { $0 == "true" }
        guard var answer = (attention == true ? attentionHalf : other).next() else { return .notFound }
        if let attention, let json = answer.json,
            let jobs = try? JSONSerialization.jsonObject(with: Data(json.utf8)) as? [[String: Any]]
        {
            let kept = jobs.filter { ["needs_review", "failed"].contains($0["state"] as? String) == attention }
            answer.json = String(decoding: try JSONSerialization.data(withJSONObject: kept), as: UTF8.self)
        }
        return answer
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct ImportStoreTests {
    private func store(_ server: StubServer) async -> ImportStore {
        let connection = await stubConnection(server)
        return ImportStore(connection: connection, interval: .milliseconds(10), toastDuration: .seconds(60))
    }

    @Test func pollsWhileAJobRunsAndStopsWhenIdle() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [
                (.ok, F.summary(running: 1, fraction: "0.25")), (.ok, F.summary(running: 1, fraction: "0.5")),
                (.ok, F.summary(review: 1)),
            ],
            "/api/imports": [(.ok, "[\(F.job("j1", state: "running"))]")],
        ])
        let store = await store(server)
        store.refresh()
        #expect(store.isPolling)
        await store.settle()

        #expect(!store.isPolling)
        #expect(server.count("* /api/imports/summary") == 3)
        #expect(store.badge == .review(1))
        #expect(store.progress == nil)

        // Idle: a refresh asks once and stops.
        store.refresh()
        await store.settle()
        #expect(server.count("* /api/imports/summary") == 4)
    }

    @Test func pollingStopsWhenTheServerIsUnreachable() async throws {
        let up = Mutex(true)
        let summaries = Mutex(0)
        let server = StubServer(["/api/server": Fixtures.server]).on("/api/imports/summary") { _ in
            summaries.withLock { $0 += 1 }
            guard up.withLock({ $0 }) else { throw URLError(.cannotConnectToHost) }
            return .json(F.summary(running: 1, fraction: "0.5"))
        }
        server.fallback = { _ in .json("[]") }
        let connection = await stubConnection(server)
        let store = ImportStore(connection: connection, interval: .milliseconds(10), toastDuration: .seconds(60))
        store.refresh()
        while summaries.withLock({ $0 }) < 3 { try await Task.sleep(for: .milliseconds(10)) }
        up.withLock { $0 = false }
        await store.settle()  // a running job keeps polling; unreachable ends it
        #expect(!connection.isConnected)
        #expect(!store.isPolling)
        let asked = summaries.withLock { $0 }
        try await Task.sleep(for: .milliseconds(100))
        #expect(summaries.withLock { $0 } == asked)
    }

    @Test func theBadgeAndRingFollowTheSummary() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [(.ok, F.summary(running: 1, review: 3, failed: 1, fraction: "0.62"))],
            "/api/imports": [(.ok, "[]")],
        ])
        let store = await store(server)
        store.refresh()
        while store.summary == nil { try await Task.sleep(for: .milliseconds(10)) }
        store.stop()
        #expect(store.badge == .failed)
        #expect(store.progress == 0.62)
        #expect(store.accessibilitySummary == "Import — 1 running, 3 waiting for review, 1 failed")
    }

    @Test func aJobThatFinishesOrNeedsReviewShowsAToastAndReloadsTheLibrary() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [
                (.ok, F.summary(running: 2)), (.ok, F.summary(running: 1)), (.ok, F.summary(review: 1)),
            ],
            "/api/imports": [
                (.ok, "[\(F.job("j1", state: "running")), \(F.job("j2", state: "queued"))]"),
                (.ok, "[\(F.job("j1", state: "done", created: F.created)), \(F.job("j2", state: "running"))]"),
                (
                    .ok,
                    "[\(F.job("j1", state: "done", created: F.created)), \(F.job("j2", state: "needs_review", actions: ["review"]))]"
                ),
            ],
        ])
        let store = await store(server)
        store.refresh()
        await store.settle()

        let toast = try #require(store.toast)
        #expect(toast.kind == .review && toast.jobID == "j2")
        #expect(toast.title == "Cocteau Twins — Treasure is ready for review")
        #expect(store.libraryChanges == 1)  // j1 created rows; j2 created nothing
        #expect(store.firstToReview?.id == "j2")
        store.dismissToast()
        #expect(store.toast == nil)
    }

    @Test func theFirstLoadIsNoChange() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [(.ok, F.summary(review: 1))],
            "/api/imports": [(.ok, "[\(F.job("j1", state: "needs_review"))]")],
        ])
        let store = await store(server)
        store.refresh()
        await store.settle()
        #expect(store.jobs.count == 1)
        #expect(store.toast == nil && store.libraryChanges == 0)
    }

    /// Jobs needing attention (`attention=true`) are listed apart from, and above, the others.
    @Test func jobsNeedingAttentionAreLoadedApart() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [(.ok, F.summary(review: 1))],
            "/api/imports": [
                (
                    .ok,
                    "[\(F.job("j1", state: "queued")), \(F.job("j2", state: "needs_review", actions: ["review"])), \(F.job("j3", state: "failed"))]"
                )
            ],
        ])
        let store = await store(server)
        store.refresh()
        await store.settle()
        #expect(store.attentionJobs.map(\.id) == ["j2", "j3"])
        #expect(store.otherJobs.map(\.id) == ["j1"])
        #expect(store.jobs.map(\.id) == ["j2", "j3", "j1"])
        #expect(store.firstToReview?.id == "j2")
        let queries = server.requests.map(\.target).filter { $0.hasPrefix("/api/imports?") }
        #expect(queries.contains { $0.contains("attention=true") })
        #expect(queries.contains { $0.contains("attention=false") && $0.contains("state=") })
    }

    @Test func retryDismissAndCancelCallTheirEndpoints() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [(.ok, F.summary(failed: 1))],
            "/api/imports": [
                (
                    .ok,
                    "[\(F.job("j1", state: "failed", actions: ["retry", "dismiss"])), \(F.job("j2", state: "queued", actions: ["cancel"]))]"
                )
            ],
            "POST /api/imports/j1/retry": [(.ok, F.read("j1", state: "queued", actions: ["cancel"]))],
            "POST /api/imports/j1/dismiss": [(.conflict, #"{"detail": "a queued job cannot be dismissed"}"#)],
            "POST /api/imports/j2/cancel": [(.ok, F.read("j2", state: "dismissed"))],
        ])
        let store = await store(server)
        store.refresh()
        await store.settle()

        await store.perform(.retry, on: "j1")
        #expect(store.job(id: "j1")?.state.known == .queued)
        await store.perform(.dismiss, on: "j1")
        #expect(store.actionError?.contains("a queued job cannot be dismissed") == true)
        store.stop()
        await store.perform(.cancel, on: "j2")
        #expect(store.job(id: "j2") == nil)
        #expect(server.count("* /api/imports/j2/cancel") == 1)
        store.stop()
    }

    @Test func jobTimesSayTodayAndYesterdayAsTheSystemDoes() throws {
        let now = Date.now
        let today = Format.time(now, now: now)
        #expect(today.contains(now.formatted(date: .omitted, time: .shortened)))
        let yesterday = try #require(Calendar.current.date(byAdding: .day, value: -1, to: now))
        #expect(
            Format.time(yesterday, now: now)
                != Format.time(yesterday, now: now.addingTimeInterval(86_400 * 3)))
        let older = try #require(Calendar.current.date(byAdding: .day, value: -10, to: now))
        #expect(Format.time(older, now: now) == older.formatted(.dateTime.day().month(.abbreviated)))
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct ImportDraftTests {
    @Test func aPastedLinkIsClassifiedByTheServerAndStarted() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/links/classify": [
                (
                    .ok,
                    #"{"link_kind": "bandcamp_album", "source_kind": "bandcamp", "import_kind": "bandcamp", "url": "https://x.bandcamp.com/album/y"}"#
                ),
                (
                    .ok,
                    #"{"link_kind": "spotify", "source_kind": "spotify", "import_kind": null, "url": "https://open.spotify.com/album/1"}"#
                ),
            ],
            "POST /api/imports": [(.created, F.read("j9", state: "queued"))],
        ])
        let draft = ImportDraft(connection: await stubConnection(server), debounce: .zero)
        draft.update("https://x.bandcamp.com/album/y")
        #expect(draft.detected == .checking)
        await draft.settle()
        #expect(draft.pill == "Bandcamp album" && draft.canStart)

        let job = try #require(await draft.start())
        #expect(job.id == "j9")
        #expect(draft.text.isEmpty)
        let body = try #require(server.requests.last?.body)
        let sent = try #require(try JSONSerialization.jsonObject(with: body) as? [String: String])
        #expect(sent == ["kind": "bandcamp", "input": "https://x.bandcamp.com/album/y"])

        draft.update("https://open.spotify.com/album/1")
        await draft.settle()
        #expect(draft.detected == .notImportable(name: "Spotify") && !draft.canStart)
        draft.update("hello")
        #expect(draft.detected == .notImportable(name: nil))
        // Folders are not imported from this Mac (the server's repositories are scanned).
        draft.update("~/Music/Incoming")
        #expect(draft.detected == .notImportable(name: nil) && !draft.canStart)
    }

    @Test func aFolderJobSaysWhereTheFolderIsInItsRepository() throws {
        func job(_ fields: String) throws -> Components.Schemas.ImportJobSummary {
            try JSONDecoder.iso8601Fractional.decode(
                Components.Schemas.ImportJobSummary.self, from: Data("{\(fields)}".utf8))
        }
        let found = try job(
            F.fields(
                "j1", state: "queued", input: "ep://downloads/Bandcamp/Cocteau%20Twins%20-%20Tr%C3%A9sor",
                repository: "downloads"))
        #expect(found.sourceLabel == "Found in downloads › Bandcamp")
        let untitled = try job(
            F.fields("j2", state: "queued", input: "ep://rips/Cocteau%20Twins%20-%20Tr%C3%A9sor")
                .replacingOccurrences(of: #""title": "Treasure""#, with: #""title": null"#))
        #expect(untitled.displayTitle == "Cocteau Twins - Trésor")
        #expect(untitled.sourceLabel == "Folder in rips")
    }

    @Test func aJobSaysWhatItCreatedCountingLooseRecordingsAsTracks() throws {
        func entity(_ id: String, type: String, title: String) -> String {
            #"{"type": "\#(type)", "id": "\#(id)", "mbid": null, "title": "\#(title)", "subtitle": null, "cover_url": null, "release_group_type": null, "date": null, "length_ms": null, "release_group_title": null, "link_ref": "\#(id)", "link": "[[\#(type):\#(id)|\#(title)]]"}"#
        }
        func job(_ created: String, entities: String = "[]") throws -> Components.Schemas.ImportJobSummary {
            try JSONDecoder.iso8601Fractional.decode(
                Components.Schemas.ImportJobSummary.self,
                from: Data("{\(F.fields("j1", state: "done", created: created, createdEntities: entities))}".utf8))
        }
        #expect(try job(F.created).doneDetail == "10 tracks · 1 new artist")
        // A single video: one recording on no track, and its new artist.
        let video = try job(
            #"{"artists": 1, "release_groups": 0, "recordings": 1, "tracks": 0, "sources": 1, "loose_recordings": 1}"#)
        #expect(video.doneDetail == "1 track · 1 new artist")
        #expect(video.importedTracks == 1)  // also the "N imported." of a job with failures
        #expect(video.createdAnything)
        // What it created, to show in the Library: the loose recording, then its new artist.
        let created = try job(
            #"{"artists": 1, "release_groups": 0, "recordings": 1, "tracks": 0, "sources": 1, "loose_recordings": 1}"#,
            entities:
                "[\(entity("r1", type: "recording", title: "Kata")), \(entity("a1", type: "artist", title: "KATE NV"))]"
        )
        #expect(
            created.createdEntities.map { EntityRef(type: $0._type, id: $0.id) } == [
                EntityRef(type: .recording, id: "r1"), EntityRef(type: .artist, id: "a1"),
            ])
        #expect(created.createdEntities.map { EntitySummary($0).pill } == ["Track", "Artist"])
        #expect(try job(F.created).createdEntities.isEmpty)  // an older job: nothing to show
        let nothing = try job(F.nothing)
        #expect(nothing.doneDetail == "Nothing new")
        #expect(!nothing.createdAnything)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct ReviewModelTests {
    private func model(_ proposal: String = F.radioProposal) async throws -> ReviewModel {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/j1": [(.ok, F.read("j1", state: "needs_review", proposal: proposal, actions: ["review"]))],
        ])
        let model = ReviewModel(jobID: "j1", connection: await stubConnection(server))
        await model.load()
        return model
    }

    @Test func questionsFollowTheTracklistWithDefaultsPreselected() async throws {
        let model = try await model()
        try #require(model.phase == .ready)
        // Open questions only, in tracklist order; the artist question sits before its entry.
        #expect(
            model.visibleRows.map(\.id) == [
                "uncertain_recording:ep#1", "metadata_not_found:ep#2", "uncertain_artist:Arca",
            ])
        #expect(model.selectedID == "uncertain_recording:ep#1")
        let first = try #require(model.selected)
        #expect(first.time == "10:02" && first.title == "Alice Coltrane — Turiya")
        #expect(first.question == "Same recording as library track?")
        #expect(model.pick(for: first)?.candidateID == "r1")
        #expect(first.options.map(\.key) == ["1", "2", "N", "U"])
        #expect(first.options.last?.title == "Leave unmatched (plain text)")
        let second = try #require(model.visibleRows.dropFirst().first)
        #expect(model.pick(for: second)?.choice == .keepAsEntered)
        // All: the answered question (its answer kept) and the matched entry too.
        model.filter = .all
        #expect(model.visibleRows.count == 6)
        let answered = try #require(model.rows.first { $0.id == "uncertain_recording:ep#4" })
        #expect(model.pick(for: answered)?.choice == .createNew && answered.timeIsEstimate)
        let matched = try #require(model.rows.last)
        #expect(matched.issue == nil && matched.outcome == "In library — Jóga")
        #expect(model.headline.items == "5 tracks · 1 matched confidently")
        #expect(model.headline.decisions == "3 need a decision")
    }

    @Test func theKeyboardChoosesAndMovesOn() async throws {
        let model = try await model()
        #expect(model.press("2"))
        #expect(model.pick(for: try #require(model.selected))?.candidateID == "r2")
        #expect(model.press("n"))
        #expect(model.pick(for: try #require(model.selected))?.choice == .createNew)
        #expect(!model.press("k"))  // not one of this question's options
        model.acceptAndNext()
        #expect(model.selectedID == "metadata_not_found:ep#2")
        #expect(model.accepted == ["uncertain_recording:ep#1"])
        model.move(1)
        #expect(model.selectedID == "uncertain_artist:Arca")
        model.move(1)
        #expect(model.selectedID == "uncertain_artist:Arca")
        model.move(-2)
        #expect(model.selectedID == "uncertain_recording:ep#1")
        // A library row found by search becomes a candidate and the pick.
        model.addCandidate(id: "r7", title: "Turiya (studio)", detail: "Björk")
        let row = try #require(model.selected)
        #expect(model.pick(for: row)?.candidateID == "r7" && row.options[2].key == "3")
    }

    /// The server lists the choices most likely first: the best candidate when it is a
    /// likely match (the radio fixture's entry 1), else "New …" (here). The first is the pick.
    @Test func noLikelyCandidateListsAndPreselectsNewFirst() async throws {
        let proposal =
            #"{"media": [], "artists": [], "releases": [], "loose_tracks": [\#(F.track("t1", "Björk", "Cocoon", start: 0))], "radio": null, "issues": [\#(F.issue("uncertain_recording:t1", kind: "uncertain_recording", subject: "t1", candidates: [F.candidate("r3", "Cocoon", score: 67), F.candidate("r4", "Cocoon (live)", score: 52)], choices: ["create_new", "pick_candidate", "skip"]))]}"#
        let model = try await model(proposal)
        let row = try #require(model.selected)
        #expect(
            row.options.map(\.title) == [
                "New recording", "Cocoon — Björk", "Cocoon (live) — Björk", "Skip — don’t import this",
            ])
        #expect(row.options.map(\.key) == ["N", "1", "2", "U"])
        #expect(model.pick(for: row)?.choice == .createNew)
        #expect(model.press("1"))
        #expect(model.pick(for: try #require(model.selected))?.candidateID == "r3")
        // A library row found by search lands after the candidates.
        model.addCandidate(id: "r7", title: "Cocoon (studio)", detail: "Björk")
        let searched = try #require(model.selected)
        #expect(
            searched.options.map(\.id) == [
                "create_new:", "pick_candidate:r3", "pick_candidate:r4", "pick_candidate:r7", "skip:",
            ])
        #expect(model.pick(for: searched)?.candidateID == "r7" && searched.options[3].key == "3")

        // A likely candidate leads: it is the pick, and says what picking it does.
        let likely = try await self.model()
        let first = try #require(likely.selected)
        #expect(first.options.first?.title == "Same recording — link to “Turiya & Ramakrishna — Björk”")
        #expect(likely.pick(for: first)?.id == first.options.first?.id)
    }

    @Test func confirmSendsTheOpenQuestionsAndChangedAnswers() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/j1": [(.ok, F.read("j1", state: "needs_review", proposal: F.radioProposal))],
            "POST /api/imports/j1/review": [(.ok, F.read("j1", state: "queued"))],
        ])
        let model = ReviewModel(jobID: "j1", connection: await stubConnection(server))
        await model.load()
        model.press("u")
        let job = try #require(await model.confirm())
        #expect(job.state == .queued)

        let body = try #require(server.requests.last?.body)
        let sent = try #require(try JSONSerialization.jsonObject(with: body) as? [String: [[String: Any]]])
        let answers = try #require(sent["answers"])
        #expect(answers.count == 3)  // the answered entry 4 is left as it is
        let byIssue = Dictionary(uniqueKeysWithValues: answers.map { ($0["issue_id"] as? String ?? "", $0) })
        #expect(byIssue["uncertain_recording:ep#1"]?["choice"] as? String == "skip")
        #expect(byIssue["metadata_not_found:ep#2"]?["choice"] as? String == "keep_as_entered")
        #expect(byIssue["uncertain_artist:Arca"]?["candidate_id"] as? String == "a1")
    }

    @Test func aKindWithoutItsOwnWordsShowsItsMessageAndChoices() async throws {
        let model = try await model(F.failureProposal)
        let row = try #require(model.selected)
        #expect(row.question == "NTS answered in a shape EP does not understand.")
        let issue = try #require(row.issue)
        #expect(ReviewModel.question(for: issue) == nil)
        #expect(row.options.map(\.title) == ["Try again"] && model.pick(for: row)?.choice == .retry)
        #expect(model.answers.map(\.choice.known) == [.retry])
    }

    /// Kinds, states and choices a newer server adds decode (open enums) and reach the
    /// generic path: the message is the question, unknown choices are not offered.
    @Test func aKindNewerThanTheAppDecodesAndRendersGenerically() async throws {
        let proposal =
            #"{"media": [], "artists": [], "releases": [], "loose_tracks": [], "radio": null, "issues": [\#(F.issue("future_kind:x", kind: "future_kind", subject: "x", type: "medium", choices: ["skip", "future_choice"], message: "Something new happened."))]}"#
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/j1": [(.ok, F.read("j1", state: "archived", proposal: proposal, actions: ["review"]))],
        ])
        let model = ReviewModel(jobID: "j1", connection: await stubConnection(server))
        await model.load()
        try #require(model.phase == .ready)
        #expect(model.job?.state.known == nil && model.job?.state.rawValue == "archived")
        let row = try #require(model.selected)
        let issue = try #require(row.issue)
        #expect(issue.kind.known == nil && issue.kind.rawValue == "future_kind")
        #expect(row.question == "Something new happened." && ReviewModel.question(for: issue) == nil)
        #expect(row.options.map(\.choice) == [.skip])
        #expect(model.answers.map(\.choice.known) == [.skip])
    }

    /// A job queued again after review reads with its answers (`Issue.answer`); the
    /// queue keeps them for the expanded row.
    @Test func aQueuedJobShowsTheAnswersGiven() async throws {
        let server = sequenced([
            "/api/server": [(.ok, Fixtures.server)],
            "/api/imports/summary": [(.ok, F.summary())],
            "/api/imports": [(.ok, "[\(F.job("j1", state: "queued"))]")],
        ])
        let store = ImportStore(connection: await stubConnection(server))
        let read = try JSONDecoder.iso8601Fractional.decode(
            Components.Schemas.ImportJobRead.self,
            from: Data(F.read("j1", state: "queued", proposal: F.radioProposal).utf8))
        store.started(read)
        await store.settle()
        let answered = try #require(store.answered["j1"])
        #expect(answered.map(\.id) == ["uncertain_recording:ep#4"])
        #expect(ReviewModel.answerTitle(for: answered[0]) == "New recording")
    }

    @Test func anIncomingTrackWithItsFileThereCanBePreviewed() async throws {
        let withMedium = ImportFixtures.radioProposal.replacingOccurrences(
            of: #"{"media": []"#,
            with:
                #"{"media": [{"key": "ep", "path": "ep://library/_work/ep.opus", "managed": true, "origin": null, "download": true, "media_type": "audio/ogg", "codec": "opus", "duration_ms": 7200000, "size": null, "sha256": null, "sample_rate": null, "bit_depth": null, "bit_rate": null, "channels": null}]"#
        )
        let job = try JSONDecoder.iso8601Fractional.decode(
            Components.Schemas.ImportJobRead.self,
            from: Data(
                ImportFixtures.read(
                    "j1", state: "needs_review", proposal: withMedium,
                    streamURLs: #"{"ep#1": "/api/imports/j1/stream?track_key=ep%231"}"#
                ).utf8))
        let rows = ReviewModel.rows(for: job)
        let first = try #require(rows.first { $0.id == "uncertain_recording:ep#1" })
        #expect(
            first.preview
                == .init(
                    streamPath: "/api/imports/j1/stream?track_key=ep%231", mediaType: "audio/ogg", startMS: 602_000,
                    endMS: nil))

        let without = try JSONDecoder.iso8601Fractional.decode(
            Components.Schemas.ImportJobRead.self,
            from: Data(ImportFixtures.read("j1", state: "needs_review", proposal: ImportFixtures.radioProposal).utf8))
        #expect(ReviewModel.rows(for: without).allSatisfy { $0.preview == nil })

        let engine = StubEngine()
        let preview = ReviewPreview { engine }
        let connection = ServerConnection(serverURL: URL(string: "http://ep.test")!, retryDelays: [])
        let firstPreview = try #require(first.preview)
        let url = try #require(connection.url(firstPreview.streamPath))
        #expect(url.absoluteString == "http://ep.test/api/imports/j1/stream?track_key=ep%231")
        preview.toggle(try #require(first.preview), rowID: first.id, url: url)
        for _ in 0..<50 where !engine.playing { try await Task.sleep(for: .milliseconds(10)) }
        #expect(engine.playing && engine.loads.first?.seconds == 602 && preview.rowID == first.id)
        preview.toggle(try #require(first.preview), rowID: first.id, url: url)
        #expect(!engine.playing && preview.rowID == nil)
    }
}
