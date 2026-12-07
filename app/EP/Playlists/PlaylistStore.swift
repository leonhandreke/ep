import EPAPI
import Foundation
import Observation
import SwiftUI

/// The playlists, for the whole app: the list (the Playlists view's left column, every
/// "Add to Playlist" menu) and the playlists loaded with their items. Every change goes
/// through here and answers with the playlist as it now is, which replaces what was shown;
/// `revision` tells the Playlists sections of the detail panels to ask again.
@Observable
final class PlaylistStore {
    typealias Playlist = Components.Schemas.PlaylistRead
    typealias Detail = Components.Schemas.PlaylistDetail
    typealias Item = Components.Schemas.PlaylistItemRead

    /// By name.
    private(set) var playlists: [Playlist] = []
    private(set) var phase = LoadPhase.idle
    /// Playlists loaded with their items, by ID.
    private(set) var details: [String: Detail] = [:]
    /// Playlists whose items could not be loaded.
    private(set) var detailErrors: [String: String] = [:]
    /// Bumped after every change.
    private(set) var revision = 0
    /// What the last change could not do, until the next one.
    private(set) var error: String?

    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private var listTask: Task<Void, Never>?
    @ObservationIgnored private var detailTasks: [String: Task<Void, Never>] = [:]

    init(connection: ServerConnection) {
        self.connection = connection
    }

    // MARK: - Loading

    func reload() {
        if playlists.isEmpty { phase = .loading }
        let client = connection.client
        connection.load(&listTask) { [self] in
            let list = try await client.listPlaylists(query: .init()).ok.body.json
            guard !Task.isCancelled else { return }
            playlists = list
            phase = .loaded
            // Playlists that went away elsewhere: their items, load errors and loads.
            let ids = Set(list.map(\.id))
            details = details.filter { ids.contains($0.key) }
            detailErrors = detailErrors.filter { ids.contains($0.key) }
            for (id, task) in detailTasks where !ids.contains(id) {
                task.cancel()
                detailTasks[id] = nil
            }
        } failed: { [self] _ in
            phase = .failed(String(localized: "Couldn’t load playlists."))
        }
    }

    /// Loads a playlist with its items (again, if loaded: content stays meanwhile).
    func load(_ id: String) {
        let client = connection.client
        connection.load(&detailTasks[id]) { [self] in
            let detail = try await client.getPlaylist(path: .init(id: id)).ok.body.json
            guard !Task.isCancelled else { return }
            detailErrors[id] = nil
            show(detail)
        } failed: { [self] _ in
            detailErrors[id] = String(localized: "Couldn’t load this playlist.")
        }
    }

    /// The playlists that hold a recording (as a library item), each with those items.
    func playlists(containing recordingID: String) async -> [Playlist]? {
        do {
            return try await connection.client.listPlaylists(query: .init(recordingId: recordingID)).ok.body.json
        } catch {
            if !ServerConnection.isCancellation(error) { connection.reportFailure(error) }
            return nil
        }
    }

    /// Waits for the loads in flight (tests).
    func settle() async {
        await listTask?.value
        for task in detailTasks.values { await task.value }
    }

    // MARK: - Changes

    /// Creates a playlist; nil if that failed.
    @discardableResult func create(name: String) async -> Playlist? {
        await change(String(localized: "Couldn’t create the playlist.")) { client in
            let playlist = try await client.createPlaylist(body: .json(.init(name: name))).created.body.json
            insert(playlist)
            return playlist
        }
    }

    func rename(_ id: String, to name: String) async {
        await change(String(localized: "Couldn’t rename the playlist.")) { client in
            let playlist = try await client.updatePlaylist(path: .init(id: id), body: .json(.init(name: name)))
                .ok.body.json
            insert(playlist)
            details[id]?.name = playlist.name
        }
    }

    func delete(_ id: String) async {
        await change(String(localized: "Couldn’t delete the playlist.")) { client in
            _ = try await client.deletePlaylist(path: .init(id: id)).noContent
            playlists.removeAll { $0.id == id }
            details[id] = nil
        }
    }

    /// Adds a library track (with the album it is on, if any) or an episode track; at the end
    /// unless `position` says where.
    func add(_ item: Components.Schemas.PlaylistItemCreate, to id: String) async {
        await change(String(localized: "Couldn’t add to the playlist.")) { client in
            show(try await client.addPlaylistItem(path: .init(id: id), body: .json(item)).created.body.json)
        }
    }

    /// Adds a track found on MusicBrainz (the "Add…" search): the server adds its whole
    /// release to the library as metadata, unless it has it, and appends the track. Nil
    /// when it was added, else what went wrong (shown by the track's row, not as `error`).
    func addFromMusicBrainz(recording recordingMBID: String, release releaseMBID: String, to id: String) async
        -> String?
    {
        defer { revision += 1 }
        do {
            switch try await connection.client.addPlaylistItemFromMusicbrainz(
                path: .init(id: id), body: .json(.init(recordingMbid: recordingMBID, releaseMbid: releaseMBID)))
            {
            case .created(let created):
                show(try created.body.json)
                return nil
            case .conflict:
                return String(localized: "The library has this album from another release, without this track.")
            case .unprocessableContent:
                return String(localized: "MusicBrainz doesn’t have this track on that release.")
            case .notFound:
                return String(localized: "This playlist is gone.")
            case .badGateway:
                return String(localized: "MusicBrainz isn’t answering. Try again in a moment.")
            case .undocumented(let status, _):
                return String(localized: "The server answered \(status).")
            }
        } catch {
            connection.reportFailure(error)
            return String(localized: "Couldn’t add to the playlist.")
        }
    }

    /// Makes a playlist and adds to it (the menus' "New Playlist…").
    func create(name: String, adding item: Components.Schemas.PlaylistItemCreate?) async {
        guard let playlist = await create(name: name), let item else { return }
        await add(item, to: playlist.id)
    }

    /// Takes items out of a playlist, all or none.
    func remove(_ itemIDs: [String], from id: String) async {
        await change(String(localized: "Couldn’t remove from the playlist.")) { client in
            guard !itemIDs.isEmpty else { return }
            show(try await client.removePlaylistItems(path: .init(id: id), query: .init(itemId: itemIDs)).ok.body.json)
        }
    }

    /// Moves items like `List.onMove`: shown at once, then sent; if that fails, the order
    /// from before comes back (unless something else showed the playlist meanwhile), and a
    /// reload asks for the server's.
    func move(in id: String, from source: IndexSet, to destination: Int) async {
        guard var detail = details[id] else { return }
        let before = detail.items
        detail.items.move(fromOffsets: source, toOffset: destination)
        details[id] = detail
        let order = detail.items.map(\.id)
        await change(String(localized: "Couldn’t reorder the playlist.")) { client in
            show(
                try await client.setPlaylistItemOrder(path: .init(id: id), body: .json(.init(itemIds: order)))
                    .ok.body.json)
        }
        guard error != nil else { return }
        if details[id]?.items.map(\.id) == order { details[id]?.items = before }
        load(id)
    }

    func dismissError() { error = nil }

    // MARK: - Private

    private func change<T>(
        _ failure: String, _ body: (Client) async throws -> T
    ) async -> T? {
        error = nil
        defer { revision += 1 }
        do {
            return try await body(connection.client)
        } catch {
            if !ServerConnection.isCancellation(error) {
                self.error = failure
                connection.reportFailure(error)
            }
            return nil
        }
    }

    /// A playlist as it now is: its items, and its line in the list.
    private func show(_ detail: Detail) {
        details[detail.id] = detail
        insert(
            Playlist(
                createdAt: detail.createdAt, id: detail.id, itemCount: detail.itemCount, lengthMs: detail.lengthMs,
                matchingItemIds: [], name: detail.name, updatedAt: detail.updatedAt))
    }

    /// Adds or replaces a playlist in the list, which stays in name order.
    private func insert(_ playlist: Playlist) {
        playlists.removeAll { $0.id == playlist.id }
        let index =
            playlists.firstIndex {
                ($0.name.lowercased(), $0.id) > (playlist.name.lowercased(), playlist.id)
            } ?? playlists.endIndex
        playlists.insert(playlist, at: index)
    }
}

extension Components.Schemas.PlaylistItemCreate {
    /// A tracks-column row: an album's track (the album comes along), else a loose recording.
    init(row: TrackRow) {
        if row.number != nil {
            self.init(trackId: row.id)
        } else {
            self.init(recordingId: row.recordingID)
        }
    }

    /// A radio episode track: only its part of the episode plays.
    init(episodeTrack id: String) {
        self.init(episodeTrackId: id)
    }
}
