import EPAPI
import SwiftUI
import UniformTypeIdentifiers

extension UTType {
    /// A track dragged onto a playlist (declared in Info.plist).
    nonisolated static let epTrack = UTType(exportedAs: "de.ndreke.ep.track")
}

/// A track being dragged onto a playlist in the playlists column, from any window: a
/// tracks-column row, a radio tracklist entry, a playlist item, or what the player bar
/// shows. It carries what "Add to Playlist" would add, and for a playlist item the
/// playlist it comes from, which takes no drop of its own items (they reorder there).
nonisolated struct TrackDrag: Codable, Sendable {
    let item: Components.Schemas.PlaylistItemCreate
    var playlistID: String?

    init(_ item: Components.Schemas.PlaylistItemCreate, fromPlaylist playlistID: String? = nil) {
        self.item = item
        self.playlistID = playlistID
    }

    /// A playlist item; nil for one that has neither recording nor episode track.
    init?(_ item: Components.Schemas.PlaylistItemRead, in playlistID: String) {
        guard let create = Components.Schemas.PlaylistItemCreate(copying: item) else { return nil }
        self.init(create, fromPlaylist: playlistID)
    }

    /// For `itemProvider` (list rows, which then drag while the list still selects and
    /// reorders its rows) and `onDrag`.
    var itemProvider: NSItemProvider {
        // As JSON, for `dropped()`. Only this app reads it.
        let provider = NSItemProvider()
        let data = try? JSONEncoder().encode(self)
        provider.registerDataRepresentation(forTypeIdentifier: UTType.epTrack.identifier, visibility: .ownProcess) {
            completion in
            completion(data, nil)
            return nil
        }
        return provider
    }

    /// The tracks being dropped, read from the drag pasteboard while the drop is handled:
    /// a dropped item provider's data loads after the drag has ended, and fails then
    /// ("The operation was cancelled"; so would `dropDestination`'s).
    static func dropped() -> [TrackDrag] {
        let type = NSPasteboard.PasteboardType(UTType.epTrack.identifier)
        return (NSPasteboard(name: .drag).pasteboardItems ?? []).compactMap { item in
            item.data(forType: type).flatMap { try? JSONDecoder().decode(TrackDrag.self, from: $0) }
        }
    }
}

extension Components.Schemas.PlaylistItemCreate {
    /// The same item for another playlist: an episode track, else the album track (and its
    /// recording) or the loose recording.
    nonisolated init?(copying item: Components.Schemas.PlaylistItemRead) {
        if let radio = item.episodeTrack {
            self.init(episodeTrackId: radio.track.id)
        } else if item.trackId != nil || item.recording != nil {
            self.init(recordingId: item.recording?.id, trackId: item.trackId)
        } else {
            return nil
        }
    }

    /// A Library track (with its album) or loose recording; nil for an artist or album.
    nonisolated init?(libraryEntity entity: LibraryEntity) {
        switch entity {
        case .track(let id): self.init(trackId: id)
        case .recording(let id): self.init(recordingId: id)
        case .artist, .releaseGroup: return nil
        }
    }
}

extension Player {
    /// What plays now, as a playlist item: the track of a single-file album playing now,
    /// a Library track or recording (a radio excerpt of one included), else the episode
    /// entry playing now. Nil for an episode between entries.
    var playlistItem: Components.Schemas.PlaylistItemCreate? {
        guard let current else { return nil }
        if case .singleFile = current.kind, let target = currentEntry?.target { return .init(libraryEntity: target) }
        if let target = current.target { return .init(libraryEntity: target) }
        if current.isEpisode, let entry = currentEntry { return .init(episodeTrack: entry.id) }
        return nil
    }
}
