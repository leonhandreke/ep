import EPAPI
import Foundation
import Observation

/// The playlist's "Add…": searches MusicBrainz for tracks by free text (title, artist or
/// album, `GET /api/musicbrainz/tracks`) and adds the chosen ones to the playlist, each with
/// its whole album as metadata (`PlaylistStore.addFromMusicBrainz`). Searches run on
/// Return, not per keystroke: MusicBrainz allows one request a second. Adds run one after
/// another (two tracks of one album must not add the album twice at once); each hit has
/// its own state.
@Observable
final class PlaylistTrackSearch {
    typealias Hit = Components.Schemas.MusicBrainzTrackHitRead

    enum AddState: Equatable {
        /// Waiting for the adds before it.
        case waiting
        case adding
        case added
        case failed(String)
    }

    let playlistID: String
    var query = ""
    private(set) var hits: [Hit] = []
    private(set) var isSearching = false
    /// What the last search said went wrong.
    private(set) var error: String?
    /// The text the hits are for.
    private(set) var searched: String?
    /// Each added (or being added) hit's state, by recording MBID.
    private(set) var states: [String: AddState] = [:]

    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private let playlists: PlaylistStore
    @ObservationIgnored private var lastAdd: Task<Void, Never>?

    init(playlistID: String, playlists: PlaylistStore, connection: ServerConnection) {
        self.playlistID = playlistID
        self.playlists = playlists
        self.connection = connection
    }

    func search() async {
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isSearching else { return }
        isSearching = true
        error = nil
        defer { isSearching = false }
        do {
            switch try await connection.client.searchMusicbrainzTracks(query: .init(q: text)) {
            case .ok(let ok):
                hits = try ok.body.json
                searched = text
                return
            case .badGateway:
                error = String(localized: "MusicBrainz isn’t answering. Try again in a moment.")
            default:
                error = String(localized: "MusicBrainz couldn’t be searched.")
            }
        } catch {
            connection.reportFailure(error)
            self.error = String(localized: "MusicBrainz couldn’t be searched.")
        }
        hits = []
    }

    /// Whether a hit can be added now: it has a release to add it from and is not on its
    /// way in.
    func canAdd(_ hit: Hit) -> Bool {
        guard hit.release != nil else { return false }
        switch states[hit.mbid] {
        case .waiting, .adding: return false
        default: return true
        }
    }

    /// Adds a hit to the playlist, after the adds before it; true when it went in.
    @discardableResult func add(_ hit: Hit) async -> Bool {
        guard canAdd(hit), let release = hit.release else { return false }
        states[hit.mbid] = .waiting
        let previous = lastAdd
        let task = Task { [self] in
            await previous?.value
            states[hit.mbid] = .adding
            let failure = await playlists.addFromMusicBrainz(
                recording: hit.mbid, release: release.mbid, to: playlistID)
            states[hit.mbid] = failure.map(AddState.failed) ?? .added
        }
        lastAdd = task
        await task.value
        return states[hit.mbid] == .added
    }
}
