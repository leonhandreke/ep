import EPAPI
import Foundation

/// How MusicBrainz search hits read (the album and track searches).
enum MusicBrainzFormat {
    /// "12 tracks"; nil without a count.
    static func tracks(_ count: Int?) -> String? {
        guard let count else { return nil }
        return count == 1 ? String(localized: "1 track") : String(localized: "\(Format.count(count)) tracks")
    }

    /// "107K listeners" (ListenBrainz); nil without a count or for nobody.
    static func listeners(_ count: Int?) -> String? {
        guard let count, count > 0 else { return nil }
        if count == 1 { return String(localized: "1 listener") }
        return String(localized: "\(count.formatted(.number.notation(.compactName))) listeners")
    }

    /// The parts that are there, joined by " · ".
    static func joined(_ parts: [String?]) -> String {
        parts.compactMap { $0?.isEmpty == false ? $0 : nil }.joined(separator: " · ")
    }
}

extension Components.Schemas.MusicBrainzHitRead {
    /// A release hit's facts: "2003 · Album · GB · 12 tracks".
    var releaseDetails: String {
        MusicBrainzFormat.joined([
            Format.year(date), releaseType, country, MusicBrainzFormat.tracks(trackCount),
        ])
    }
}

extension Components.Schemas.MusicBrainzTrackReleaseRead {
    /// The album a track hit is added from: "Promises · 2021 · Album".
    var details: String {
        MusicBrainzFormat.joined([title, Format.year(date), releaseType])
    }
}

extension Components.Schemas.MusicBrainzTrackHitRead {
    /// What the library has of it already, if anything.
    var libraryHint: String? {
        if libraryRecordingId != nil { return String(localized: "In library") }
        if release?.libraryReleaseGroupId != nil { return String(localized: "Album in library") }
        return nil
    }
}

extension Components.Schemas.MusicBrainzTrackHitRead {
    /// The artist and how many people listened: "Phil Collins · 107K listeners".
    var artistDetails: String {
        MusicBrainzFormat.joined([artistCredit, MusicBrainzFormat.listeners(listenerCount)])
    }
}
