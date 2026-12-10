import EPAPI
import SwiftUI

/// A sheet over a main window (`WindowModel.present(_:)`): editing, creating by hand,
/// adding from MusicBrainz, importing or reviewing an import. `done` gets what was created (the note editor links to it; elsewhere the window shows
/// it).
struct WindowSheet: Identifiable {
    enum Kind {
        case edit(EditTarget)
        /// Create by hand: the kinds offered (one, or album and recording for the note's
        /// "New album or recording…"), a name to start with, a credit to start with.
        case create(kinds: [Creator.Kind], name: String, credit: [CreditPart])
        case musicBrainz(query: String)
        /// Add an album from MusicBrainz, as metadata only (File ▸ Add Album from MusicBrainz…).
        case musicBrainzAlbum
        /// Search MusicBrainz for tracks and add them to a playlist (its header's "Add…").
        case playlistAdd(playlistID: String)
        /// The import sheet (start and jobs), with a link to start from; the link field
        /// takes the keyboard unless the sheet was opened for its jobs (⇧⌘I).
        case importer(link: String?, focusLink: Bool = true)
        /// The review sheet of an import job; `fromImporter`: opened from the import sheet,
        /// which Confirm and Later go back to.
        case review(jobID: String, fromImporter: Bool = false)
        /// The radio entries whose MusicBrainz candidates wait for a decision.
        case matchReview
    }

    let id = UUID()
    var kind: Kind
    var done: ((CreatedEntity) -> Void)?
}
