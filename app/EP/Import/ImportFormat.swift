import EPAPI
import Foundation

/// What job rows, the active job card, the toast and the review sheet say about a job.
extension Components.Schemas.ImportJobSummary {
    /// "Fennesz — Agora", else the input (a link, or the folder's name).
    var displayTitle: String {
        if let title {
            return subtitle.map { "\($0) — \(title)" } ?? title
        }
        if kind == .folder {
            return RepositoryURI(input)?.lastComponent ?? input
        }
        return ImportFormat.shortLink(input)
    }

    /// "Bandcamp album"; a folder: where it is, "Folder in downloads › Bandcamp", or
    /// "Found in downloads › Bandcamp" when a repository's watcher or scan queued it.
    var sourceLabel: String {
        if let linkKind { return linkKind.displayName }
        guard kind == .folder else { return kind.displayName }
        guard let folder = RepositoryURI(input) else { return String(localized: "Folder") }
        let parent = folder.parent.displayText
        return repository != nil
            ? String(localized: "Found in \(parent)") : String(localized: "Folder in \(parent)")
    }

    /// The tracks the last apply created: album tracks and loose recordings (a single
    /// video: a recording on no track) alike.
    var importedTracks: Int { created.tracks + created.looseRecordings }

    /// "10 tracks · 1 new artist" (what the last apply created; ``importedTracks``).
    var doneDetail: String {
        let tracks = importedTracks
        guard tracks + created.recordings + created.artists + created.releaseGroups > 0 else {
            return String(localized: "Nothing new")
        }
        var parts = [tracks == 1 ? String(localized: "1 track") : String(localized: "\(tracks) tracks")]
        if created.artists > 0 {
            parts.append(
                created.artists == 1
                    ? String(localized: "1 new artist") : String(localized: "\(created.artists) new artists"))
        }
        return parts.joined(separator: " · ")
    }

    /// Whether every open issue is a failure a retry tries again (downloads, reads).
    var onlyFailures: Bool { counts.failed > 0 && counts.failed == openIssues }

    /// Whether the job put anything into the library on its last apply.
    var createdAnything: Bool {
        created.artists + created.releaseGroups + created.recordings + created.tracks + created.sources > 0
    }
}

extension Components.Schemas.LinkKind {
    var displayName: String {
        switch self {
        case .bandcampAlbum: String(localized: "Bandcamp album")
        case .bandcampTrack: String(localized: "Bandcamp track")
        case .youtubeVideo: String(localized: "YouTube video")
        case .youtubePlaylist: String(localized: "YouTube playlist")
        case .ntsEpisode: String(localized: "NTS episode")
        case .mixcloudCloudcast: String(localized: "Mixcloud show")
        case .soundcloud: "SoundCloud"
        case .spotify: "Spotify"
        }
    }
}

extension Components.Schemas.ImportKind {
    var displayName: String {
        switch self {
        case .folder: String(localized: "Folder")
        case .bandcamp: "Bandcamp"
        case .youtube: "YouTube"
        case .nts: "NTS"
        case .mixcloud: "Mixcloud"
        }
    }
}

extension Components.Schemas.ImportStep {
    /// The four segments of the active job's progress strip.
    var title: String {
        switch self {
        case .metadata: String(localized: "Fetching metadata")
        case .matching: String(localized: "Matching")
        case .downloading: String(localized: "Downloading")
        case .applying: String(localized: "Applying")
        }
    }
}

enum ImportFormat {
    /// "youtube.com/playlist?list=PL…" for a long link.
    static func shortLink(_ link: String) -> String {
        var text = link
        for prefix in ["https://", "http://", "www."] where text.hasPrefix(prefix) {
            text.removeFirst(prefix.count)
        }
        return text.count > 48 ? String(text.prefix(47)) + "…" : text
    }

    /// "22:41:07" (log lines).
    static func clock(_ date: Date) -> String {
        date.formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits).second(.twoDigits))
    }

    /// "10:02", "1:12:40" (a position in an episode).
    static func position(ms: Int) -> String {
        let seconds = ms / 1000
        let (h, m, s) = (seconds / 3600, seconds / 60 % 60, seconds % 60)
        return h > 0
            ? "\(h):\(String(format: "%02d", m)):\(String(format: "%02d", s))" : "\(m):\(String(format: "%02d", s))"
    }

    /// A match score (0–100) as the design writes it: "0.82".
    static func score(_ score: Double) -> String {
        (score / 100).formatted(.number.precision(.fractionLength(2)))
    }
}

// MARK: - Match review

/// What the match review sheet says about a radio entry.
extension Components.Schemas.MatchReviewEntryRead {
    /// "Area — Green Light", as the station wrote it.
    var displayTitle: String { "\(artistText) — \(titleText)" }

    /// "Late Night Tapes · Episode 12 · 14 Mar 2025".
    var episodeLine: String {
        [show.name, episode.name, Format.day(episode.broadcastAt)].compactMap { $0 }.joined(separator: " · ")
    }

    /// "43:19" into the episode ("~43:19": an estimate); nil without a time.
    var time: String? {
        guard let startMs else { return nil }
        return (offsetIsEstimate ? "~" : "") + ImportFormat.position(ms: startMs)
    }
}

/// What the match review sheet says about a candidate.
extension Components.Schemas.MatchCandidateRead {
    /// "Green Light — Area".
    var displayTitle: String { artistCredit.isEmpty ? title : "\(title) — \(artistCredit)" }

    /// "Fragments of the Morning · Album · 1990", with "not added" when accepting adds no
    /// album (the release it is on is a compilation of others, live, a DJ mix); nil if no
    /// release is known.
    var releaseLine: String? {
        guard let releaseTitle else { return nil }
        let parts = [releaseTitle, releaseType, Format.year(releaseDate)].compactMap { $0 }
        let line = parts.joined(separator: " · ")
        return releaseAddable ? line : String(localized: "\(line) (not added)")
    }

    /// "3:47 · title fits 80 · search by title and artist".
    var detailLine: String {
        [Format.duration(ms: lengthMs), reasonDetail.isEmpty ? nil : reasonDetail, foundBy.isEmpty ? nil : foundBy]
            .compactMap { $0 }.joined(separator: " · ")
    }
}
