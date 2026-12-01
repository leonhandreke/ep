import EPAPI

/// An entity a note, tag or panel is about: its type and internal ID.
nonisolated struct EntityRef: Hashable, Codable, Sendable {
    var type: Components.Schemas.EntityType
    var id: String

    /// The Library entity to navigate to; nil for radio shows and episodes (Radio view).
    var libraryEntity: LibraryEntity? {
        switch type {
        case .artist: .artist(id)
        case .releaseGroup: .releaseGroup(id)
        case .recording: .recording(id)
        case .radioShow, .radioEpisode: nil
        }
    }
}
