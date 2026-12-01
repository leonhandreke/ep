import EPAPI
import SwiftUI

/// The three Library list columns, for focus and arrow-key movement between them.
enum LibraryColumn: Hashable {
    case artists, releaseGroups, tracks
}

/// The Library's three columns. ← and → move the focus between them; moving right into
/// a column with nothing selected selects its first row.
struct LibraryColumns: View {
    @Environment(LibraryBrowser.self) private var browser
    @FocusState private var focus: LibraryColumn?

    var body: some View {
        ColumnGrid(spec: .library) {
            ListColumn(id: "artists", label: "Artists", background: Palette.side) {
                ArtistsColumn(focus: $focus) { moveRight(from: .artists) }
            }
            ListColumn(id: "releaseGroups", label: "Albums") {
                ReleaseGroupsColumn(focus: $focus, moveLeft: { focus = .artists }) { moveRight(from: .releaseGroups) }
            }
            ListColumn(id: "tracks", label: "Tracks", trailingBorder: false) {
                TracksColumn(focus: $focus) { focus = .releaseGroups }
            }
        }
    }

    private func moveRight(from column: LibraryColumn) {
        switch column {
        case .artists:
            guard browser.location.artistID != nil, browser.artist != nil else { return }
            if browser.location.album == nil {
                if let first = browser.releaseGroups.first {
                    browser.select(album: .releaseGroup(first.id))
                } else if (browser.artist?.counts.shownLooseRecordings ?? 0) > 0 {
                    browser.select(album: .looseTracks)
                } else if let first = browser.appearances.first {
                    browser.select(album: .releaseGroup(first.id))
                } else {
                    return
                }
            }
            focus = .releaseGroups
        case .releaseGroups:
            guard browser.location.album != nil, let first = browser.tracks.first else { return }
            if browser.location.trackID == nil { browser.select(track: first.id) }
            focus = .tracks
        case .tracks:
            break
        }
    }
}
