import EPAPI
import Foundation

// What Settings shows of the generated types (shared formatting: Design/Format.swift).

extension Components.Schemas.RepositoryRead {
    /// "managed", "watched since 17 Nov 2026" (since its baseline: what was there before is
    /// imported only by a scan), "managed · watched", "" (§10).
    var roleText: String {
        let watching = watched ? (baselineText ?? String(localized: "watched")) : nil
        return [managed ? String(localized: "managed") : nil, watching].compactMap(\.self).joined(separator: " · ")
    }

    /// "importing", "last import 21:02", "last import 3 Nov", "idle".
    func statusText(now: Date = .now) -> String {
        switch status {
        case .importing: return String(localized: "importing")
        case .idle:
            guard let last = lastImportAt else { return String(localized: "idle") }
            return String(localized: "last import \(SettingsFormat.when(last, now: now))")
        }
    }

    /// "watched since 17 Nov 2026"; nil while not watched (or not yet).
    var baselineText: String? {
        guard watched, let baselineAt else { return nil }
        return Format.day(baselineAt).map { String(localized: "watched since \($0)") }
    }
}

enum SettingsFormat {
    /// "21:02" today, else "Yesterday at 21:02", "3 Nov".
    static func when(_ date: Date, now: Date = .now) -> String {
        Calendar.autoupdatingCurrent.isDate(date, inSameDayAs: now)
            ? date.formatted(date: .omitted, time: .shortened) : Format.time(date, now: now)
    }

    /// What a scan did: "Queued 3 imports", "Queued 1 import", "Nothing new to import".
    static func scanResult(_ queued: Int) -> String {
        switch queued {
        case 0: String(localized: "Nothing new to import")
        case 1: String(localized: "Queued 1 import")
        default: String(localized: "Queued \(Format.count(queued)) imports")
        }
    }
}
