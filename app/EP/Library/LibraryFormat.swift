import EPAPI
import Foundation

// What the Library shows of the generated types (shared formatting: Design/Format.swift).

extension Components.Schemas.PlayState {
    /// The row tooltip and the icon's VoiceOver label (board 5).
    var label: String {
        switch self {
        case .file: String(localized: "Playable from its own file")
        case .slice: String(localized: "Playable from a range of a single-file album")
        case .radioExcerpt: String(localized: "Playable only as an excerpt inside a radio episode")
        case .linkOnly: String(localized: "Link only — opens in browser")
        case .noSource: String(localized: "No source — metadata only")
        case .fileMissing: String(localized: "File missing on disk")
        }
    }
}

extension Components.Schemas.ReleaseGroupType {
    /// User-facing type pill: Album, EP, Single, Compilation, Other.
    var displayName: String {
        switch self {
        case .album: String(localized: "Album")
        case .ep: "EP"
        case .single: String(localized: "Single")
        case .compilation: String(localized: "Compilation")
        case .other: String(localized: "Other")
        }
    }
}
