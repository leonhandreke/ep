import EPAPI
import SwiftUI

/// What a link, backlink, search result or radio appearance opens
/// (`WindowModel.open(_:newWindow:)`): an entity, or a radio episode track in its episode.
nonisolated struct OpenTarget: Hashable, Codable, Sendable {
    var entity: EntityRef
    /// An episode track of `entity` (an episode).
    var episodeTrackID: String?
}
