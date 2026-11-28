import EPAPI
import Foundation

/// What the release-groups column has selected: an album, or the artist's loose tracks
/// (recordings on no release group).
nonisolated enum AlbumSelection: Hashable {
    case releaseGroup(String)
    case looseTracks

    var releaseGroupID: String? {
        if case .releaseGroup(let id) = self { id } else { nil }
    }
}

/// Where the Library view is: the selected artist → album → track, left to right. Part
/// of an entry of the window's navigation history (`WindowLocation`). `trackID` is a track's ID in an album and a
/// recording's ID among loose tracks (the rows are recordings there).
nonisolated struct LibraryLocation: Hashable {
    var artistID: String?
    var album: AlbumSelection?
    var trackID: String?
}

/// Something `LibraryBrowser.navigate(to:)` can show. Later stages (note links, search
/// results, "Show playing") navigate through it.
nonisolated enum LibraryEntity: Hashable, Codable, Sendable {
    case artist(String)
    case releaseGroup(String)
    case track(String)
    case recording(String)
}

extension LibraryLocation: NavigationLocation {}

extension Components.Schemas.ArtistCreditRead {
    /// The artist to show a credited thing under: `preferred` if the credit names it,
    /// else the first credited artist.
    func artistID(preferring preferred: String?) -> String? {
        if let preferred, names.contains(where: { $0.artistId == preferred }) { return preferred }
        return names.first?.artistId
    }
}
