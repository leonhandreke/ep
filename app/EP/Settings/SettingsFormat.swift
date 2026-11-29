import EPAPI
import Foundation

// What Settings shows of the generated types (shared formatting: Design/Format.swift).

extension Components.Schemas.WatchDirRead {
    /// The folder as this Mac sees it ("~/Downloads/Music"), else the server's path.
    var displayPath: String { Format.abbreviatingHome(hostPath ?? path) }

    /// "last import 21:02", "importing", "idle", "paused" (§10).
    func statusText(now: Date = .now) -> String {
        switch status {
        case .paused: return String(localized: "paused")
        case .importing: return String(localized: "importing")
        case .idle:
            guard let last = lastImportAt else { return String(localized: "idle") }
            let when =
                Calendar.autoupdatingCurrent.isDate(last, inSameDayAs: now)
                ? last.formatted(date: .omitted, time: .shortened) : Format.time(last, now: now)
            return String(localized: "last import \(when)")
        }
    }
}
