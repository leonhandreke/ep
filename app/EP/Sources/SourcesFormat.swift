import EPAPI
import Foundation

// What the Sources show of the generated types (shared formatting: Design/Format.swift).

extension Components.Schemas.SourceKind {
    var displayName: String {
        switch self {
        case .file: String(localized: "File")
        case .slice: String(localized: "Range")
        case .youtube: "YouTube"
        case .bandcamp: "Bandcamp"
        case .soundcloud: "SoundCloud"
        case .nts: "NTS"
        case .spotify: "Spotify"
        case .torrent: String(localized: "Torrent")
        }
    }
}

// MARK: - What a source option shows (the popover)

extension Components.Schemas.RecordingSourceRead {
    /// "File", "Range in a file", "Range in radio episode", "Link".
    var title: String {
        switch role {
        case .file: String(localized: "File")
        case .slice: String(localized: "Range in a file")
        case .radioExcerpt: String(localized: "Range in radio episode")
        case .link: String(localized: "Link")
        }
    }

    /// The codec chip: "FLAC 16/44.1", "MP3 320", "OPUS".
    var codecChip: String? {
        guard let file, let codec = file.codec ?? source.codec else { return nil }
        let name = codec.uppercased()
        if let depth = file.bitDepth, let rate = file.sampleRate {
            // A technical figure, written the same everywhere: "44.1".
            let kHz = (Double(rate) / 1000).formatted(
                .number.precision(.fractionLength(0...1)).locale(Locale(identifier: "en_US_POSIX")))
            return "\(name) \(depth)/\(kHz)"
        }
        if let bitRate = file.bitRate { return "\(name) \(bitRate / 1000)" }
        return name
    }

    /// Where it came from: "from Bandcamp · 3 Jan 2026"; a link: "YouTube".
    var provenance: String {
        if role == .link { return source.kind.displayName }
        let origin = ancestors.first { $0.kind != .file && $0.kind != .slice }.map {
            String(localized: "from \($0.kind.displayName)")
        }
        let added = source.createdAt.formatted(.dateTime.day().month(.abbreviated).year())
        return [origin, added].compactMap(\.self).joined(separator: " · ")
    }

    /// The second line: the file's path on this Mac (else the server's), the episode and
    /// time range of an excerpt, or the link.
    var location: String {
        switch role {
        case .radioExcerpt:
            let episode = radio.map { radio in
                [radio.show.name, Format.day(radio.episode.broadcastAt)].compactMap(\.self)
                    .joined(separator: " — ")
            }
            return [episode, range].compactMap(\.self).joined(separator: " · ")
        case .link:
            return source.uri ?? ""
        case .file, .slice:
            let path = file.map { $0.hostPath ?? $0.path } ?? source.uri ?? ""
            return [path, role == .slice ? range : nil].compactMap(\.self).joined(separator: " · ")
        }
    }

    /// "28:02 – 32:51".
    private var range: String? {
        guard let start = Format.duration(ms: source.startMs) else { return nil }
        guard let end = Format.duration(ms: source.endMs) else { return start }
        return "\(start) – \(end)"
    }

    /// A known file that is not at its path.
    var isMissing: Bool { file.map { !$0.exists } ?? false }
}

// MARK: - What a source shows (the track panel's Sources section)

extension Components.Schemas.RecordingSourceRead {
    var symbol: String {
        if isMissing { return "exclamationmark.circle" }
        switch role {
        case .file: return "doc"
        case .slice: return "scissors"
        case .radioExcerpt: return "dot.radiowaves.left.and.right"
        case .link: return "link"
        }
    }

    /// "FLAC · 16-bit · 44.1 kHz · stereo · 1,411 kbps".
    var formatLine: String? {
        guard let file else { return nil }
        let container = SourcesFormat.container(file.mediaType)
        let codec = (file.codec ?? source.codec).map { $0.uppercased() }
        let name = [container, codec == container ? nil : codec].compactMap(\.self).joined(separator: "/")
        return [
            name.isEmpty ? nil : name,
            file.bitDepth.map { String(localized: "\($0)-bit") },
            file.sampleRate.map(SourcesFormat.sampleRate),
            file.channels.map(SourcesFormat.channels),
            file.bitRate.map { String(localized: "\(Format.count(($0 + 500) / 1000)) kbps") },
        ]
        .compactMap(\.self).joined(separator: " · ")
    }

    /// "4:05 · 28.4 MB"; for a range of a file (or an episode): "whole file 1:00:00 · …".
    var figures: String? {
        let duration = Format.duration(ms: file?.durationMs ?? source.durationMs)
        let size = (file?.size ?? source.size).map(SourcesFormat.size)
        let parts = [duration, size].compactMap(\.self)
        guard !parts.isEmpty else { return nil }
        let figures = parts.joined(separator: " · ")
        return role == .file ? figures : String(localized: "whole file \(figures)")
    }
}

extension Components.Schemas.SourceRead {
    /// A link's URL, a file's path on this Mac (else the server's).
    var locationText: String {
        Format.abbreviatingHome(hostPath ?? uri ?? "")
    }
}

extension Components.Schemas.SourceImportRead {
    /// The page URL, or the folder (on this Mac when known).
    var inputText: String {
        Format.abbreviatingHome(inputHostPath ?? input)
    }
}

enum SourcesFormat {
    /// "FLAC", "MP3", "M4A", "OGG" from a media type.
    static func container(_ mediaType: String) -> String? {
        guard let subtype = mediaType.split(separator: "/").last.map(String.init), !subtype.isEmpty else {
            return nil
        }
        switch subtype.lowercased() {
        case "mpeg", "mp3": return "MP3"
        case "flac", "x-flac": return "FLAC"
        case "mp4", "x-m4a", "m4a", "aac": return "M4A"
        case "wav", "x-wav", "wave": return "WAV"
        case "aiff", "x-aiff": return "AIFF"
        default: return subtype.uppercased()
        }
    }

    /// "44.1 kHz".
    static func sampleRate(_ hertz: Int) -> String {
        let kHz = (Double(hertz) / 1000).formatted(.number.precision(.fractionLength(0...1)))
        return String(localized: "\(kHz) kHz")
    }

    static func channels(_ count: Int) -> String {
        switch count {
        case 1: String(localized: "mono")
        case 2: String(localized: "stereo")
        default: String(localized: "\(count) ch")
        }
    }

    /// "28.4 MB".
    static func size(_ bytes: Int) -> String {
        Int64(bytes).formatted(.byteCount(style: .file))
    }
}
