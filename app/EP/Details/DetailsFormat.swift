import EPAPI
import SwiftUI

// What the detail panels show of the generated types (shared formatting: Design/Format.swift).

extension Components.Schemas.EntityType {
    /// The user-facing kind (design §13.21): ARTIST, ALBUM, TRACK, SHOW, EPISODE (shown uppercase).
    var kindLabel: String {
        switch self {
        case .artist: String(localized: "Artist")
        case .releaseGroup: String(localized: "Album")
        case .recording: String(localized: "Track")
        case .radioShow: String(localized: "Show")
        case .radioEpisode: String(localized: "Episode")
        }
    }
}

extension Components.Schemas.ServiceLinkRead {
    /// "Wikipedia", "Wikipedia (de)" for another language than English, "Bandcamp".
    var title: String {
        let name = service.displayName
        guard service == .wikipedia, let label, !label.isEmpty, label.lowercased() != "en" else { return name }
        return "\(name) (\(label))"
    }
}

extension Components.Schemas.LinkService {
    var displayName: String {
        switch self {
        case .wikipedia: "Wikipedia"
        case .bandcamp: "Bandcamp"
        case .spotify: "Spotify"
        case .musicbrainz: "MusicBrainz"
        }
    }

    /// The service's logo (Simple Icons; a template image in the asset catalog).
    var logo: ImageResource {
        switch self {
        case .wikipedia: .serviceWikipedia
        case .bandcamp: .serviceBandcamp
        case .spotify: .serviceSpotify
        case .musicbrainz: .serviceMusicbrainz
        }
    }
}
