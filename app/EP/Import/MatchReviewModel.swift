import EPAPI
import Foundation
import Observation

/// The match review sheet: radio entries whose MusicBrainz lookup did not take a recording
/// without asking, each with its candidates (`GET /api/match-review`). A person accepts one
/// (the entry gets that recording and, unless "Also add the album" is off, its album, as
/// an automatic match does), says none of them is it, or searches MusicBrainz for more
/// (`POST /api/match-review/{id}`). A decided entry leaves the list and the next is selected.
///
/// Keyboard: ↑↓ entry, 1–9 candidate, ↩ accept the chosen candidate (the first unless
/// another was chosen), ⌫ none of these, A album on or off, / search, Space play the entry.
@Observable
final class MatchReviewModel {
    typealias Entry = Components.Schemas.MatchReviewEntryRead
    typealias Candidate = Components.Schemas.MatchCandidateRead

    static let pageSize = 100

    private(set) var phase = SheetPhase.loading
    private(set) var entries: [Entry] = []
    /// Entries in the queue, also those past the first page.
    private(set) var total = 0
    private(set) var selectedID: String?
    /// The candidate chosen per entry (the first until another is chosen).
    private(set) var chosen: [String: String] = [:]
    /// Accepting also adds the album the recording is on (as an automatic match does).
    var addAlbum = true
    private(set) var isSubmitting = false
    private(set) var error: String?
    /// How many entries were decided while the sheet was open.
    private(set) var decided = 0

    @ObservationIgnored private let connection: ServerConnection
    /// Called after a decision (the queue's count changed; accepting may have added an
    /// album), with what was decided.
    @ObservationIgnored var onDecision: ((Components.Schemas.MatchReviewAction) -> Void)?

    init(connection: ServerConnection) {
        self.connection = connection
    }

    // MARK: - Loading

    func load() async {
        phase = .loading
        do {
            let ok = try await connection.client.listMatchReview(query: .init(limit: Self.pageSize)).ok
            entries = try ok.body.json
            total = ok.headers.xTotalCount
            if selectedID == nil || !entries.contains(where: { $0.episodeTrackId == selectedID }) {
                selectedID = entries.first?.episodeTrackId
            }
            phase = .ready
        } catch {
            connection.reportFailure(error)
            phase = .failed(String(localized: "The matches to review couldn’t be loaded."))
        }
    }

    // MARK: - Selection

    var selected: Entry? { entries.first { $0.episodeTrackId == selectedID } }

    func select(_ id: String) {
        selectedID = id
        error = nil
    }

    func move(_ offset: Int) {
        guard let index = entries.firstIndex(where: { $0.episodeTrackId == selectedID }) else {
            selectedID = entries.first?.episodeTrackId
            return
        }
        let next = min(max(index + offset, 0), entries.count - 1)
        select(entries[next].episodeTrackId)
    }

    /// The candidate ↩ accepts for an entry: the one chosen, else the first.
    func choice(for entry: Entry) -> Candidate? {
        entry.candidates.first { $0.id == chosen[entry.episodeTrackId] } ?? entry.candidates.first
    }

    func choose(_ candidate: Candidate, in entry: Entry) {
        chosen[entry.episodeTrackId] = candidate.id
    }

    /// A key: "1"–"9" chooses that candidate of the selected entry, "a" turns adding the
    /// album on or off. Whether the key did something.
    @discardableResult func press(_ characters: String) -> Bool {
        guard let entry = selected else { return false }
        if characters.lowercased() == "a" {
            addAlbum.toggle()
            return true
        }
        guard let number = Int(characters), (1...9).contains(number), number <= entry.candidates.count else {
            return false
        }
        choose(entry.candidates[number - 1], in: entry)
        return true
    }

    // MARK: - Decisions

    /// Accepts the selected entry's chosen candidate (or `candidate`).
    func accept(_ candidate: Candidate? = nil) async {
        guard let entry = selected, let candidate = candidate ?? choice(for: entry) else { return }
        await send(entry, .init(action: .accept, album: addAlbum, candidateId: candidate.id))
    }

    /// None of the selected entry's candidates is it.
    func reject() async {
        guard let entry = selected else { return }
        await send(entry, .init(action: .reject))
    }

    /// Searches MusicBrainz for the selected entry: the hits become its first candidates.
    func search(_ query: String) async {
        let query = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let entry = selected, !query.isEmpty else { return }
        await send(entry, .init(action: .search, query: query))
    }

    private func send(_ entry: Entry, _ request: Components.Schemas.MatchReviewRequest) async {
        guard !isSubmitting else { return }
        isSubmitting = true
        error = nil
        defer { isSubmitting = false }
        let id = entry.episodeTrackId
        do {
            let output = try await connection.client.reviewMatch(
                path: .init(episodeTrackId: id), body: .json(request))
            switch output {
            case .ok(let ok): update(try ok.body.json, after: request.action)
            case .conflict(let conflict): error = try conflict.body.json.detail
            case .notFound: remove(id)
            case .badGateway(let failure): error = try failure.body.json.detail
            default: error = String(localized: "That didn’t work. Load the list again and retry.")
            }
        } catch {
            connection.reportFailure(error)
            self.error = String(localized: "The server couldn’t be reached.")
        }
    }

    /// The entry as the server answered: decided, it leaves the list (the next one is
    /// selected); searched, it shows its new candidates, the first chosen.
    private func update(_ entry: Entry, after action: Components.Schemas.MatchReviewAction) {
        let id = entry.episodeTrackId
        if action != .search {
            decided += 1
            onDecision?(action)
        }
        if entry.candidates.isEmpty { return remove(id) }
        if let index = entries.firstIndex(where: { $0.episodeTrackId == id }) { entries[index] = entry }
        chosen[id] = entry.candidates.first?.id
        if action == .search, !entry.candidates.contains(where: { $0.reason == .searched }) {
            error = String(localized: "MusicBrainz found nothing for that.")
        }
    }

    private func remove(_ id: String) {
        guard let index = entries.firstIndex(where: { $0.episodeTrackId == id }) else { return }
        entries.remove(at: index)
        total = max(0, total - 1)
        chosen[id] = nil
        if selectedID == id {
            selectedID = entries.isEmpty ? nil : entries[min(index, entries.count - 1)].episodeTrackId
        }
    }
}
