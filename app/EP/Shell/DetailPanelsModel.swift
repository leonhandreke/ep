import EPAPI
import Foundation
import Observation

/// A window's detail panels (§3.7): the Library's three (artist, album, track) and the
/// Radio view's two (the episode or show, and the selected tracklist entry's recording),
/// each an `EntityDetails` following the selection. A note saved in one panel may link to
/// what another of its view shows, so the others reload ("Linked from"); a note saved or
/// deleted on a recording changes the note icons of the rows that show it
/// (`onHasNoteChanged`).
@Observable
final class DetailPanelsModel {
    let artist: EntityDetails
    let album: EntityDetails
    let track: EntityDetails
    /// The Radio view's left panel: the episode, else the show.
    let radio: EntityDetails
    /// The Radio view's right panel: the recording of the selected tracklist entry, as
    /// the Library's track panel shows it.
    let radioTrack: EntityDetails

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
        let radio = EntityDetails(connection: connection)
        let radioTrack = EntityDetails(connection: connection)
        radio.onNoteSaved = { [weak radioTrack] in radioTrack?.reload() }
        radioTrack.onNoteSaved = { [weak radio] in radio?.reload() }
        radioTrack.onHasNoteChanged = onHasNoteChanged
        self.radio = radio
        self.radioTrack = radioTrack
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

    /// The selected tracklist entry's recording (nil: no entry, or an unmatched one).
    func show(radioRecordingID recordingID: String?) {
        radioTrack.show(recordingID.map { EntityRef(type: .recording, id: $0) })
    }

    func reload() {
        artist.reload()
        album.reload()
        track.reload()
        radio.reload()
        radioTrack.reload()
    }
}
