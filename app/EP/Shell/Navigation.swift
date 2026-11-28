/// A place a window's view can be: one entry of its navigation history. A new history
/// starts at the empty location (nothing selected).
nonisolated protocol NavigationLocation: Hashable {
    init()
}

/// The column a navigation changed, for coalescing: the first, second or third list
/// column (Library: artist, album, track; Radio: show, episode, entry), or a jump
/// (links, back/forward, search) that is never coalesced.
enum NavigationColumn {
    case first, second, third, jump

    static let artist = first, album = second, track = third
}

/// A navigation history: what the toolbar's Back / Forward and ⌘[ / ⌘] act on (the
/// window's `WindowNavigation`, across both views).
protocol HistoryNavigating: AnyObject {
    var canGoBack: Bool { get }
    var canGoForward: Bool { get }
    func goBack()
    func goForward()
}

/// Back/forward through the locations a window's view has shown (⌘[ / ⌘]). Holding an
/// arrow key in one column would otherwise fill it with every row passed: a change in the
/// same column as the previous one, within `coalescing`, replaces that entry instead.
/// Each window has one (`WindowNavigation`), for both views.
struct NavigationHistory<Location: NavigationLocation> {
    typealias Column = NavigationColumn

    private(set) var entries: [Location] = [Location()]
    private(set) var index = 0
    var limit = 200
    var coalescing: Duration = .milliseconds(800)

    private var lastPush: (column: Column, at: ContinuousClock.Instant)?

    var current: Location { entries[index] }
    var canGoBack: Bool { index > 0 }
    var canGoForward: Bool { index < entries.count - 1 }

    /// Records a new location: forward entries are dropped.
    mutating func push(_ location: Location, column: Column, at now: ContinuousClock.Instant = .now) {
        guard location != current else { return }
        if column != .jump, let lastPush, lastPush.column == column, now - lastPush.at < coalescing, index > 0 {
            entries[index] = location
            entries.removeSubrange((index + 1)...)
        } else {
            entries.removeSubrange((index + 1)...)
            entries.append(location)
            if entries.count > limit { entries.removeFirst(entries.count - limit) }
            index = entries.count - 1
        }
        self.lastPush = (column, now)
    }

    /// Changes the current entry in place (selecting a track is not a navigation).
    mutating func replaceCurrent(_ location: Location) {
        entries[index] = location
    }

    mutating func back() -> Location? {
        guard canGoBack else { return nil }
        index -= 1
        lastPush = nil
        return current
    }

    mutating func forward() -> Location? {
        guard canGoForward else { return nil }
        index += 1
        lastPush = nil
        return current
    }
}
