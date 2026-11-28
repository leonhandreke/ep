import EPAPI
import Foundation
import Observation

/// A window's detail panels (§3.7): the Library's three (artist, album, track) and the
/// Radio view's tabbed one, each an `EntityDetails` following the selection. A note saved
/// in one Library panel may link to what another shows, so the other two reload ("Linked
/// from"); a note saved or deleted changes the note icons of the rows that show it
/// (`onHasNoteChanged`).
@Observable
final class DetailPanelsModel {
    let artist: EntityDetails
    let album: EntityDetails
    let track: EntityDetails
    /// The Radio panel: the episode, else the show.
    let radio: EntityDetails

    init(connection: ServerConnection, onHasNoteChanged: @escaping (EntityRef, Bool) -> Void) {
        let artist = EntityDetails(connection: connection)
        let album = EntityDetails(connection: connection)
        let track = EntityDetails(connection: connection)
        artist.onNoteSaved = { [weak album, weak track] in
            album?.reload(); track?.reload()
        }
        album.onNoteSaved = { [weak artist, weak track] in
            artist?.reload(); track?.reload()
        }
        track.onNoteSaved = { [weak artist, weak album] in
            artist?.reload(); album?.reload()
        }
        for details in [artist, album, track] {
            details.onHasNoteChanged = onHasNoteChanged
        }
        self.artist = artist
        self.album = album
        self.track = track
        radio = EntityDetails(connection: connection)
    }

    // MARK: - Following the selection

    func show(artistID: String?) {
        artist.show(artistID.map { EntityRef(type: .artist, id: $0) })
    }

    /// Loose tracks are no entity: the album panel shows nothing then.
    func show(album selection: AlbumSelection?) {
        album.show(selection?.releaseGroupID.map { EntityRef(type: .releaseGroup, id: $0) })
    }

    /// A track's note and tags are its recording's.
    func show(recordingID: String?) {
        track.show(recordingID.map { EntityRef(type: .recording, id: $0) })
    }

    func show(radio location: RadioLocation) {
        radio.show(
            location.episodeID.map { EntityRef(type: .radioEpisode, id: $0) }
                ?? location.showID.map { EntityRef(type: .radioShow, id: $0) })
    }

    func reload() {
        artist.reload()
        album.reload()
        track.reload()
        radio.reload()
    }
}
