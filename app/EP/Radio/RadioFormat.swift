import EPAPI
import Foundation

// What the Radio rows show of the generated types (shared formatting: Design/Format.swift).

extension Components.Schemas.RadioStation {
    var displayName: String {
        switch self {
        case .nts: "NTS"
        case .mixcloud: "Mixcloud"
        }
    }
}

enum RadioFormat {
    /// "14 Mar 2025 · London".
    static func episodeMeta(_ episode: Components.Schemas.RadioEpisodeRead) -> String {
        [Format.day(episode.broadcastAt), episode.location].compactMap { $0?.isEmpty == false ? $0 : nil }
            .joined(separator: " · ")
    }

    /// "31 tracks · 2:00:00 · 22 matched".
    static func tracklistMeta(_ episode: Components.Schemas.RadioEpisodeDetail) -> String {
        let count = episode.tracks.count
        let matched = episode.tracks.filter { $0.recording != nil }.count
        return [
            count == 1 ? String(localized: "1 track") : String(localized: "\(count) tracks"),
            Format.duration(ms: episode.durationMs),
            String(localized: "\(matched) matched"),
        ]
        .compactMap(\.self).joined(separator: " · ")
    }

    /// The episode track's time in the episode: "28:02", "~58:40" when estimated; "" without one.
    static func time(_ track: Components.Schemas.RadioEpisodeTrackRead) -> String {
        guard let time = Format.duration(ms: track.startMs) else { return "" }
        return track.offsetIsEstimate ? "~" + time : time
    }

    /// The state column: "in library", "only this excerpt", "not matched". "in library" says
    /// whether the library plays it from a file of its own. An estimated time is in the
    /// tooltip (`help`), and the time itself shows it ("~", italics).
    static func state(_ track: Components.Schemas.RadioEpisodeTrackRead) -> String {
        switch track.state {
        case .inLibrary:
            track.libraryPlayback != nil
                ? String(localized: "in library") : String(localized: "in library, no file")
        case .excerptOnly: String(localized: "only this excerpt")
        case .notMatched: String(localized: "not matched")
        }
    }

    /// The row tooltip: the state, then "Time estimated." for an estimated time.
    static func help(_ track: Components.Schemas.RadioEpisodeTrackRead) -> String {
        let state: String =
            switch track.state {
            case .inLibrary:
                track.libraryPlayback != nil
                    ? String(localized: "Matched to a library recording that plays from its own file")
                    : String(localized: "Matched to a library recording with no file of its own")
            case .excerptOnly: String(localized: "Matched to a recording known only from radio")
            case .notMatched: String(localized: "Not matched")
            }
        guard track.offsetIsEstimate && track.startMs != nil else { return state }
        return state + "\n" + String(localized: "Time estimated.")
    }
}
