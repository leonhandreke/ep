import EPAPI
import Foundation
import Observation

/// The review sheet (design 7.2, decision 10): every issue of a job as a question row,
/// whatever its kind, with the options its `choices` and `candidates` give; the default
/// preselected, so only the uncertain rows need attention. Keyboard: ↑↓ question, 1–9
/// candidate, N new, U leave out, K keep as entered, R try again, ↩ accept & next,
/// ⌘↩ confirm all.
///
/// Kinds the app has words for get their question; any other kind (one the backend adds
/// later, decoded as an open enum with `known == nil`) shows its message and its choices,
/// so the sheet never depends on the list. A choice this app does not know is not offered.
@Observable
final class ReviewModel {
    typealias Issue = Components.Schemas.Issue
    /// The choices this app knows; a choice a newer server adds is not offered.
    typealias Choice = Components.Schemas.KnownChoice

    enum Filter: Hashable { case uncertain, all }

    /// One answer a question offers: a candidate, or a choice without one.
    struct Option: Identifiable, Hashable {
        var choice: Choice
        var candidateID: String?
        var title: String
        var detail: String?
        var score: Double?
        /// The key that picks it: "1"–"9", "N", "U", "K", "R".
        var key: String?
        var id: String { "\(choice.rawValue):\(candidateID ?? "")" }
    }

    /// A question row (an issue), or under "All" an item that needed no question.
    struct Row: Identifiable, Equatable {
        var id: String
        var issue: Issue?
        /// Position in an episode ("10:02"), for radio entries.
        var time: String?
        var timeIsEstimate = false
        /// "Alice Coltrane — Turiya and Ramakrishna".
        var title: String
        /// "Same recording as library track?", or what became of an item without a question.
        var question: String
        var options: [Option] = []
        /// What the item is matched to, for one without a question.
        var outcome: String?
        /// "TRACK 4 OF 31 · 10:02".
        var eyebrow: String
        /// The incoming side of the comparison: label → value.
        var incoming: [(String, String)] = []
        /// The incoming track's audio, for Space (preview), once its file is there.
        var preview: Preview?
        var isOpen: Bool { issue != nil && issue?.answer == nil }

        static func == (lhs: Row, rhs: Row) -> Bool {
            lhs.id == rhs.id && lhs.issue == rhs.issue && lhs.options == rhs.options && lhs.preview == rhs.preview
        }
    }

    /// Where an incoming track's audio is: its stream (`stream_urls`, a path on the server,
    /// `GET /imports/{id}/stream?track_key=`) serves its medium's whole file; the track is
    /// `startMS..<endMS` of it.
    struct Preview: Equatable {
        var streamPath: String
        var mediaType: String
        var startMS: Int
        var endMS: Int?
    }

    private(set) var phase = SheetPhase.loading
    private(set) var job: Components.Schemas.ImportJobRead?
    private(set) var rows: [Row] = []
    var filter = Filter.uncertain {
        didSet { keepSelectionVisible() }
    }
    private(set) var selectedID: String?
    /// The option chosen per issue (defaults until changed).
    private(set) var picks: [String: Option.ID] = [:]
    /// Rows accepted with ↩ (shown as done; Confirm sends everything anyway).
    private(set) var accepted: Set<String> = []
    private(set) var isSubmitting = false
    private(set) var error: String?

    let jobID: String
    @ObservationIgnored private let connection: ServerConnection

    init(jobID: String, connection: ServerConnection) {
        self.jobID = jobID
        self.connection = connection
    }

    // MARK: - Loading

    func load() async {
        phase = .loading
        do {
            switch try await connection.client.getImportJob(path: .init(id: jobID)) {
            case .ok(let ok): show(try ok.body.json)
            case .notFound: phase = .failed(String(localized: "This import is gone."))
            default: phase = .failed(String(localized: "This import couldn’t be loaded."))
            }
        } catch {
            connection.reportFailure(error)
            phase = .failed(String(localized: "This import couldn’t be loaded."))
        }
    }

    /// Builds the rows from a job read (also for tests).
    func show(_ job: Components.Schemas.ImportJobRead) {
        self.job = job
        rows = Self.rows(for: job)
        picks = [:]
        for row in rows {
            guard let issue = row.issue, let pick = Self.defaultOption(for: issue, in: row.options) else { continue }
            picks[issue.id] = pick.id
        }
        phase = .ready
        if selectedID == nil || !rows.contains(where: { $0.id == selectedID }) {
            selectedID = (rows.first(where: \.isOpen) ?? rows.first)?.id
        }
        if !rows.contains(where: \.isOpen) { filter = .all }
        keepSelectionVisible()
    }

    var openCount: Int { rows.filter(\.isOpen).count }

    var visibleRows: [Row] {
        filter == .all ? rows : rows.filter(\.isOpen)
    }

    var selected: Row? { rows.first { $0.id == selectedID } }

    func pick(for row: Row) -> Option? {
        guard let issue = row.issue, let id = picks[issue.id] else { return nil }
        return row.options.first { $0.id == id }
    }

    /// "31 tracks · 26 matched confidently · 5 need a decision".
    var headline: (items: String, decisions: String?) {
        guard let job else { return ("", nil) }
        let proposal = job.proposal
        let items: String
        if let radio = proposal?.radio {
            let tracks = Self.tracks(of: proposal)
            let questioned = Set(rows.compactMap { $0.issue?.subject.key })
            let confident = tracks.filter {
                !questioned.contains($0.key) && Self.isMatched($0.target)
            }.count
            items = String(
                localized: "\(radio.entries.count) tracks · \(confident) matched confidently")
        } else {
            let count = Self.tracks(of: proposal).count
            items = count == 1 ? String(localized: "1 track") : String(localized: "\(count) tracks")
        }
        let open = openCount
        guard open > 0 else { return (items, nil) }
        return (
            items, open == 1 ? String(localized: "1 needs a decision") : String(localized: "\(open) need a decision")
        )
    }

    // MARK: - Keyboard and choosing

    func select(_ id: String) { selectedID = id }

    /// ↑ / ↓ through the rows shown.
    func move(_ offset: Int) {
        let shown = visibleRows
        guard !shown.isEmpty else { return }
        let index = shown.firstIndex { $0.id == selectedID } ?? (offset > 0 ? -1 : shown.count)
        selectedID = shown[min(max(index + offset, 0), shown.count - 1)].id
    }

    func choose(_ option: Option, in row: Row) {
        guard let issue = row.issue, row.options.contains(option) else { return }
        picks[issue.id] = option.id
    }

    /// A key typed in the sheet: picks the selected question's option with that key.
    @discardableResult
    func press(_ key: String) -> Bool {
        guard let row = selected, let option = row.options.first(where: { $0.key == key.uppercased() }) else {
            return false
        }
        choose(option, in: row)
        return true
    }

    /// ↩: accepts the selected question's pick and goes to the next open question.
    func acceptAndNext() {
        guard let row = selected else { return }
        if row.issue != nil { accepted.insert(row.id) }
        let shown = visibleRows
        guard let index = shown.firstIndex(where: { $0.id == row.id }) else { return }
        let rest = shown[(index + 1)...] + shown[..<index]
        if let next = rest.first(where: { $0.isOpen && !accepted.contains($0.id) }) ?? shown.dropFirst(index + 1).first
        {
            selectedID = next.id
        }
    }

    /// A library row found with "Search the library for another…": offered as a
    /// candidate of the selected question, and chosen.
    func addCandidate(id: String, title: String, detail: String?) {
        guard let row = selected, let issue = row.issue, let index = rows.firstIndex(where: { $0.id == row.id })
        else { return }
        var option = Option(choice: .pickCandidate, candidateID: id, title: title, detail: detail)
        if let existing = rows[index].options.first(where: { $0.id == option.id }) {
            option = existing
        } else {
            let options = rows[index].options
            let candidates = options.filter { $0.choice == .pickCandidate }.count
            option.key = candidates < 9 ? String(candidates + 1) : nil
            // After the candidates, wherever they are (the choices come most likely first,
            // so "New …" may lead); without any, where `pick_candidate` is among the choices.
            let position: Int
            if let last = options.lastIndex(where: { $0.choice == .pickCandidate }) {
                position = last + 1
            } else {
                let choices = issue.choices.compactMap(\.known)
                let rank = choices.firstIndex(of: .pickCandidate) ?? choices.count
                position = options.filter { (choices.firstIndex(of: $0.choice) ?? choices.count) < rank }.count
            }
            rows[index].options.insert(option, at: position)
        }
        picks[issue.id] = option.id
    }

    /// What the selected question's "Search the library for another…" searches: the
    /// type of library row the issue may be answered with (any row of it, not only a
    /// candidate), nil for kinds that take only their candidates.
    var searchType: Components.Schemas.EntityType? {
        guard let issue = selected?.issue, issue.choices.contains(where: { $0 == .pickCandidate }),
            let kind = issue.kind.known
        else { return nil }
        return Self.searchTypes[kind]
    }

    // MARK: - Confirming

    /// The answers Confirm sends: every open question's pick, and any answered question
    /// whose pick was changed.
    var answers: [Components.Schemas.IssueAnswer] {
        rows.compactMap { row in
            guard let issue = row.issue, let pick = pick(for: row) else { return nil }
            if let answer = issue.answer, answer.choice == pick.choice, answer.candidateId == pick.candidateID {
                return nil
            }
            return .init(candidateId: pick.candidateID, choice: .init(pick.choice), issueId: issue.id)
        }
    }

    var canConfirm: Bool { !answers.isEmpty && !isSubmitting }

    /// Sends the answers (`POST /imports/{id}/review`): the job runs again with them.
    /// Returns the job as it is now, nil when nothing was sent or it failed (`error`).
    func confirm() async -> Components.Schemas.ImportJobRead? {
        let answers = answers
        guard !answers.isEmpty else { return nil }
        isSubmitting = true
        error = nil
        defer { isSubmitting = false }
        do {
            switch try await connection.client.reviewImportJob(
                path: .init(id: jobID), body: .json(.init(answers: answers)))
            {
            case .ok(let ok):
                return try ok.body.json
            case .conflict(let conflict):
                error = String(localized: "This import moved on: \((try? conflict.body.json.detail) ?? "").")
            case .unprocessableContent:
                error = String(localized: "Some answers don’t fit any more. Close and review again.")
            case .notFound:
                error = String(localized: "This import is gone.")
            case .undocumented(let status, _):
                error = String(localized: "The server answered \(status).")
            }
        } catch {
            connection.reportFailure(error)
            self.error = String(localized: "The server can’t be reached.")
        }
        return nil
    }

    private func keepSelectionVisible() {
        let shown = visibleRows
        if !shown.contains(where: { $0.id == selectedID }) { selectedID = shown.first?.id }
    }
}
