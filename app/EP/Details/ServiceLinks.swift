import EPAPI
import Observation

/// The links of the artist or album a panel shows (`GET /api/artists/{id}/links`,
/// `GET /api/release-groups/{id}/links`), owned by the panel, so the panel adds the LINKS
/// section only when there is something to show (no gap for an entity without links).
/// The server asks MusicBrainz (cached for a day), so a first load can take a moment:
/// `showsLoading` turns on after 300 ms.
@Observable
final class ServiceLinks {
    /// Its own, not `LoadPhase`: what loaded is in the phase (the view shows the section
    /// only for links), and MusicBrainz not answering is told apart from a failure.
    enum Phase: Equatable {
        case idle, loading
        case loaded([Components.Schemas.ServiceLinkRead])
        /// MusicBrainz did not answer (502).
        case unreachable
        case failed
    }

    private(set) var ref: EntityRef?
    private(set) var phase = Phase.idle
    private(set) var showsLoading = false

    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private var task: Task<Void, Never>?

    init(connection: ServerConnection) {
        self.connection = connection
    }

    /// Whether the panel shows the section: links, a failure, or a load that takes long.
    var isShown: Bool {
        switch phase {
        case .idle: false
        case .loading: showsLoading
        case .loaded(let links): !links.isEmpty
        case .unreachable, .failed: true
        }
    }

    /// Loads the links of `ref` (an artist or album; anything else has none).
    func show(_ ref: EntityRef?) {
        guard ref != self.ref else { return }
        self.ref = ref
        load()
    }

    func retry() { load() }

    /// Waits for the load in flight (tests).
    func settle() async { await task?.value }

    private func load() {
        showsLoading = false
        guard let ref, ref.type == .artist || ref.type == .releaseGroup else {
            task?.cancel()
            phase = .idle
            return
        }
        phase = .loading
        let client = connection.client
        connection.load(&task) { [self] in
            let reveal = Task {
                try? await Task.sleep(for: Metrics.skeletonDelay)
                if !Task.isCancelled, phase == .loading { showsLoading = true }
            }
            defer { reveal.cancel() }
            let next = try await Self.fetch(ref, client: client)
            guard !Task.isCancelled else { return }
            phase = next
        } failed: { [self] _ in
            phase = .failed
        }
    }

    private static func fetch(_ ref: EntityRef, client: Client) async throws -> Phase {
        switch ref.type {
        case .artist:
            switch try await client.listArtistLinks(path: .init(id: ref.id)) {
            case .ok(let ok): return .loaded(try ok.body.json)
            case .notFound: return .loaded([])
            case .badGateway: return .unreachable
            default: return .failed
            }
        case .releaseGroup:
            switch try await client.listReleaseGroupLinks(path: .init(id: ref.id)) {
            case .ok(let ok): return .loaded(try ok.body.json)
            case .notFound: return .loaded([])
            case .badGateway: return .unreachable
            default: return .failed
            }
        default:
            return .idle
        }
    }
}
