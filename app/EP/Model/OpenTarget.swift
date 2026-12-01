import Foundation

/// What a link, backlink, search result or radio appearance opens
/// (`WindowModel.open(_:newWindow:)`): an entity, or a radio episode track in its episode.
nonisolated struct OpenTarget: Hashable, Codable, Sendable {
    var entity: EntityRef
    /// An episode track of `entity` (an episode).
    var episodeTrackID: String?
}

/// What a new main window opens to (⌥⌘-click). The token makes every request a new
/// window, even for a target another window was opened to.
nonisolated struct WindowTarget: Hashable, Codable, Sendable {
    var target: OpenTarget
    var token = UUID()
}
