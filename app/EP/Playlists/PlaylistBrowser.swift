import EPAPI
import Foundation
import Observation

/// Where the Playlists view is: the selected playlist and item. Part of an entry of the
/// window's navigation history (`WindowLocation`).
nonisolated struct PlaylistLocation: NavigationLocation {
    var playlistID: String?
    var itemID: String?
}

/// One window's Playlists view: which playlist it shows (the app's `PlaylistStore` holds
/// the playlists themselves). Its location is in the window's one history, like the
/// Library's and the Radio view's.
@Observable
final class PlaylistBrowser {
    let navigation: WindowNavigation
    let store: PlaylistStore
    var location: PlaylistLocation { navigation.location.playlists }

    /// Set by the window to hand a playlist to the app's player.
    @ObservationIgnored var onPlay: ((Components.Schemas.PlaylistDetail, String?) -> Void)?

    init(store: PlaylistStore, navigation: WindowNavigation) {
        self.store = store
        self.navigation = navigation
        navigation.playlists = self
    }

    /// The selected playlist with its items, once loaded.
    var playlist: Components.Schemas.PlaylistDetail? {
        location.playlistID.flatMap { store.details[$0] }
    }

    func select(playlist id: String?) {
        guard id != location.playlistID else { return }
        go(to: PlaylistLocation(playlistID: id), column: .first)
    }

    /// Selecting an item changes the current history entry, it does not add one.
    func select(item id: String?) {
        guard id != location.itemID else { return }
        navigation.replaceCurrent { $0.playlists.itemID = id }
    }

    /// Shows a playlist (a chip in a track's Playlists section, a new playlist).
    func navigate(to id: String) {
        go(to: PlaylistLocation(playlistID: id), column: .jump)
    }

    /// Plays the playlist from an item (or the start), the rest queued.
    func play(from itemID: String? = nil) {
        guard let playlist else { return }
        onPlay?(playlist, itemID)
    }

    func reload() {
        store.reload()
        if let id = location.playlistID { store.load(id) }
    }

    /// The app's list changed (a playlist deleted in another window, or gone on the server
    /// at a reload): a selected playlist no longer in it is let go, in place (no history
    /// entry, the window stays in the view it shows), as the window deleting it does.
    func listChanged() {
        guard let id = location.playlistID, !store.playlists.contains(where: { $0.id == id }) else { return }
        navigation.replaceCurrent { $0.playlists = PlaylistLocation() }
    }

    func showChanges(from before: PlaylistLocation) {
        if let id = location.playlistID, id != before.playlistID { store.load(id) }
    }

    private func go(to target: PlaylistLocation, column: NavigationColumn) {
        let before = location
        navigation.go(to: .playlists, column: column) { $0.playlists = target }
        showChanges(from: before)
    }
}
