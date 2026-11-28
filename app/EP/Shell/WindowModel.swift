import EPAPI
import Foundation
import Observation

/// One main window's state (decision 13: each window has its own): its navigation
/// history, the Library, Radio and Playlists browsers, the detail panels and the search
/// palette. `EPApp` makes one per window; `MainWindow` keeps it and lays it out. The
/// app-wide stores (connection, player, playlists, imports) are shared by all windows.
@Observable
final class WindowModel {
    /// The window's one navigation history, across the Library and the Radio view: the
    /// view shown and where each is.
    let navigation: WindowNavigation
    /// The Library: its artist list (filter, toggle) and its selection.
    let artists: ArtistList
    let browser: LibraryBrowser
    /// The Radio view: shows, episodes, tracklist.
    let radio: RadioBrowser
    /// The Playlists view (the playlists are the app's).
    let playlistBrowser: PlaylistBrowser
    /// The detail panels, following the selection.
    let details: DetailPanelsModel
    /// What the search palette (⌘K, ⌘F) searches; it keeps what was typed while closed.
    let search: SearchStore

    init(connection: ServerConnection, player: Player, playlists: PlaylistStore) {
        let navigation = WindowNavigation()
        self.navigation = navigation
        let artists = ArtistList(connection: connection)
        self.artists = artists
        let browser = LibraryBrowser(connection: connection, navigation: navigation)
        browser.onPlay = { [weak player] in player?.play($0) }
        self.browser = browser
        // A note saved or deleted: the note icons of the rows that show it.
        details = DetailPanelsModel(connection: connection) { [weak artists, weak browser] ref, hasNote in
            if ref.type == .artist { artists?.setHasNote(hasNote, artistID: ref.id) }
            browser?.setHasNote(hasNote, for: ref)
        }
        let radio = RadioBrowser(connection: connection, navigation: navigation)
        radio.onPlay = { [weak player] episode, trackID in player?.playEpisode(episode, from: trackID) }
        self.radio = radio
        let playlistBrowser = PlaylistBrowser(store: playlists, navigation: navigation)
        playlistBrowser.onPlay = { [weak player] playlist, item in player?.play(playlist: playlist, from: item) }
        self.playlistBrowser = playlistBrowser
        search = SearchStore(connection: connection)
    }

    /// The view shown: part of the window's location.
    var section: AppSection { navigation.location.section }
}
