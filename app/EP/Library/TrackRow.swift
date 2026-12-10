import EPAPI
import Foundation

/// One row of the tracks column, from an album's track or a loose recording: what the
/// row shows, mapped from the generated types (no decoding of its own).
struct TrackRow: Identifiable, Hashable {
    /// The track's ID in an album; the recording's ID among loose tracks.
    let id: String
    let recordingID: String
    let disc: Int
    /// Position on its disc; nil for loose tracks.
    let number: Int?
    let title: String
    let lengthMS: Int?
    let playState: Components.Schemas.PlayState
    /// How the row plays (the player's input: what to stream, the radio entry, the link).
    let playability: Components.Schemas.PlayabilityRead
    /// The recording's artist credit, as shown ("Björk feat. Mark Bell").
    let artistName: String
    /// The credit's first artist (the player's artist link).
    let artistID: String?
    /// The 160 pt note column: the state, or a credit that differs from the album's.
    let note: Note?
    /// The note link to the recording ("Copy Link").
    let link: String
    /// The recording has a note (the note marker beside the play state).
    var hasNote: Bool
    /// A radio tracklist entry is matched to the recording (the radio marker).
    let playedOnRadio: Bool
    /// A playlist holds the recording (the playlist marker).
    let inPlaylist: Bool
    /// The recording's own cover (`cover_url`: a loose recording's is the picture in its
    /// file) for a row not from an album; nil for an album's track (the album's cover).
    let coverPath: String?

    struct Note: Hashable {
        var text: String
        var isDanger = false
        /// A differing artist credit (12 pt `--text2`) rather than a state.
        var isCredit = false
    }

    init(track: Components.Schemas.TrackRead, albumCreditID: String) {
        let recording = track.recording
        id = track.id
        recordingID = recording.id
        disc = track.disc
        number = track.position
        title = track.title ?? recording.title
        lengthMS = recording.lengthMs
        playState = track.playability.state
        playability = track.playability
        artistName = recording.artistCredit.name
        self.artistID = recording.artistCredit.names.first?.artistId
        link = recording.link
        hasNote = recording.hasNote
        playedOnRadio = recording.playedOnRadio
        inPlaylist = recording.inPlaylist
        coverPath = nil
        let credit = recording.artistCredit
        note = Self.note(
            for: track.playability,
            credit: credit.id == albumCreditID ? nil : credit.name
        )
    }

    init(looseRecording recording: Components.Schemas.PlayableRecordingRead, artistID: String) {
        id = recording.id
        recordingID = recording.id
        disc = 1
        number = nil
        title = recording.title
        lengthMS = recording.lengthMs
        playState = recording.playability.state
        playability = recording.playability
        artistName = recording.artistCredit.name
        self.artistID = recording.artistCredit.names.first?.artistId
        link = recording.link
        hasNote = recording.hasNote
        playedOnRadio = recording.playedOnRadio
        inPlaylist = recording.inPlaylist
        coverPath = recording.coverUrl
        let names = recording.artistCredit.names
        let differs = names.count != 1 || names.first?.artistId != artistID
        note = Self.note(for: recording.playability, credit: differs ? recording.artistCredit.name : nil)
    }

    /// A recording on its own (played from search): shown and played like a loose track.
    init(recording: Components.Schemas.RecordingDetail) {
        id = recording.id
        recordingID = recording.id
        disc = 1
        number = nil
        title = recording.title
        lengthMS = recording.lengthMs
        playState = recording.playability.state
        playability = recording.playability
        artistName = recording.artistCredit.name
        self.artistID = recording.artistCredit.names.first?.artistId
        link = recording.link
        hasNote = recording.hasNote
        playedOnRadio = recording.playedOnRadio
        inPlaylist = recording.inPlaylist
        coverPath = recording.coverUrl
        note = Self.note(for: recording.playability, credit: nil)
    }

    /// State text first ("only in a radio episode", "Bandcamp link", "no source", "file
    /// missing"); for rows that play from a file, the differing credit.
    private static func note(for playability: Components.Schemas.PlayabilityRead, credit: String?) -> Note? {
        switch playability.state {
        case .radioExcerpt: Note(text: String(localized: "only in a radio episode"))
        case .linkOnly:
            Note(
                text: playability.link.map { String(localized: "\($0.kind.displayName) link") }
                    ?? String(localized: "link only"))
        case .noSource: Note(text: String(localized: "no source"))
        case .fileMissing: Note(text: String(localized: "file missing"), isDanger: true)
        case .file, .slice: credit.map { Note(text: $0, isCredit: true) }
        }
    }

    /// Link-only, no-source and missing-file titles are dimmed; no-source is also italic.
    var isDimmed: Bool { [.linkOnly, .noSource, .fileMissing].contains(playState) }
    var isItalic: Bool { playState == .noSource }
}

extension Components.Schemas.PlayState {
    /// Whether a track in this state plays in the app.
    var plays: Bool { [.file, .slice, .radioExcerpt].contains(self) }
}
