import Foundation

/// Display formatting that several features share: durations, counts, dates, paths. A
/// feature's own formatting, and its display extensions on the generated types, live in
/// its `<Feature>Format.swift`.
enum Format {
    /// "1997" from a partial date "1997[-09[-22]]".
    static func year(_ date: String?) -> String? {
        guard let date, date.count >= 4 else { return nil }
        return String(date.prefix(4))
    }

    /// "4:05", "1:02:03" (tabular in the views).
    static func duration(ms: Int?) -> String? {
        guard let ms else { return nil }
        let seconds = (ms + 500) / 1000
        let (h, m, s) = (seconds / 3600, seconds / 60 % 60, seconds % 60)
        return h > 0 ? String(format: "%d:%02d:%02d", h, m, s) : String(format: "%d:%02d", m, s)
    }

    static func count(_ n: Int) -> String { n.formatted(.number.grouping(.automatic)) }

    /// "2 Feb 2025" from "2025-02-02" (a whole date), in the user's locale.
    static func day(_ date: String?) -> String? {
        guard let date, let parsed = try? Date(date, strategy: .iso8601.year().month().day()) else { return date }
        return parsed.formatted(.dateTime.day().month(.abbreviated).year().locale(.current))
    }

    /// "14 Mar 2025".
    static func day(_ date: Date?) -> String? {
        date?.formatted(.dateTime.day().month(.abbreviated).year())
    }

    static func abbreviatingHome(_ path: String) -> String {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return path.hasPrefix(home + "/") || path == home ? "~" + path.dropFirst(home.count) : path
    }

    /// "Today at 22:30", "Yesterday at 21:02" (the system's relative words, in the user's
    /// language: "Heute, 22:30"), else "3 Nov".
    static func time(_ date: Date, now: Date = .now, calendar: Calendar = .autoupdatingCurrent) -> String {
        guard let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
            calendar.isDate(date, inSameDayAs: now) || calendar.isDate(date, inSameDayAs: yesterday)
        else {
            return date.formatted(.dateTime.day().month(.abbreviated))
        }
        return relativeFormatter.string(from: date)
    }

    /// Relative day words ("Today", "Yesterday") with the time.
    private static let relativeFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = .autoupdatingCurrent
        formatter.doesRelativeDateFormatting = true
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter
    }()
}
