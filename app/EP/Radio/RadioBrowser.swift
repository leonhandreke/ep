import EPAPI
import Foundation
import Observation

/// Where the Radio view is: the selected show → episode → episode track. Part of an
/// entry of the window's navigation history (`WindowLocation`).
nonisolated struct RadioLocation: NavigationLocation {
    var showID: String?
    var episodeID: String?
    var trackID: String?
}

/// One window's Radio view (§6): the shows, the selected show's episodes, the selected
/// episode with its tracklist; its location is in the window's one history
/// (`WindowNavigation`, shared with the Library). Selection flows left
/// to right like the Library's (`LibraryBrowser`); `navigate(to:)` shows a show, an
/// episode or an episode track from anywhere else (links, backlinks, search, "Show playing").
@Observable
final class RadioBrowser: HistoryNavigating {
    typealias Phase = LibraryBrowser.Phase

    /// The window's history, which holds where the Radio view is.
    let navigation: WindowNavigation
    var location: RadioLocation { navigation.location.radio }

    private(set) var shows: [Components.Schemas.RadioShowRead] = []
    private(set) var showsPhase = Phase.idle

    private(set) var show: Components.Schemas.RadioShowDetail?
    private(set) var episodes: [Components.Schemas.RadioEpisodeRead] = []
    private(set) var episodesPhase = Phase.idle

    private(set) var episode: Components.Schemas.RadioEpisodeDetail?
    private(set) var episodePhase = Phase.idle
    /// Re-pointing an episode track failed (shown over the tracklist until the next change).
    private(set) var trackError: String?

    /// The episode's tracks, in tracklist order.
    var tracks: [Components.Schemas.RadioEpisodeTrackRead] { episode?.tracks ?? [] }

    var selectedTrack: Components.Schemas.RadioEpisodeTrackRead? {
        guard let id = location.trackID else { return nil }
        return tracks.first { $0.id == id }
    }

    /// Set by the window to hand "play from here" to the app's player.
    @ObservationIgnored var onPlay: ((Components.Schemas.RadioEpisodeDetail, String?) -> Void)?

    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private var showsTask: Task<Void, Never>?
    @ObservationIgnored private var showTask: Task<Void, Never>?
    @ObservationIgnored private var episodeTask: Task<Void, Never>?
    @ObservationIgnored private var navigateTask: Task<Void, Never>?
    @ObservationIgnored private var trackTask: Task<Void, Never>?

    /// `navigation`: the window's history (one of its own when nil, for tests).
    init(
        connection: ServerConnection, navigation: WindowNavigation? = nil,
        clock: @escaping () -> ContinuousClock.Instant = { .now }
    ) {
        self.connection = connection
        self.navigation = navigation ?? WindowNavigation(clock: clock)
        self.navigation.radio = self
    }

    // MARK: - Selection

    func select(show id: String?) {
        guard id != location.showID else { return }
        navigateTask?.cancel()
        go(to: RadioLocation(showID: id), column: .first)
    }

    func select(episode id: String?) {
        guard id != location.episodeID else { return }
        navigateTask?.cancel()
        go(to: RadioLocation(showID: location.showID, episodeID: id), column: .second)
    }

    /// Selecting an episode track changes the current history entry, it does not add one.
    func select(track id: String?) {
        guard id != location.trackID else { return }
        navigation.replaceCurrent { $0.radio.trackID = id }
    }

    // MARK: - History (the window's)

    var canGoBack: Bool { navigation.canGoBack }
    var canGoForward: Bool { navigation.canGoForward }
    func goBack() { navigation.goBack() }
    func goForward() { navigation.goForward() }

    // MARK: - Navigation entry point

    /// Shows a radio show, an episode or one of its tracks, and records it in the history.
    /// An episode is asked for its show (one request).
    func navigate(to target: OpenTarget) {
        navigateTask?.cancel()
        navigateTask = Task {
            do {
                let location = try await resolve(target)
                guard !Task.isCancelled, let location else { return }
                go(to: location, column: .jump)
            } catch {
                guard !ServerConnection.isCancellation(error) else { return }
                connection.reportFailure(error)
            }
        }
    }

    func resolve(_ target: OpenTarget) async throws -> RadioLocation? {
        switch target.entity.type {
        case .radioShow:
            return RadioLocation(showID: target.entity.id)
        case .radioEpisode:
            let id = target.entity.id
            if let episode, episode.id == id {
                return RadioLocation(showID: episode.showId, episodeID: id, trackID: target.episodeTrackID)
            }
            let episode = try await connection.client.getRadioEpisode(path: .init(id: id)).ok.body.json
            return RadioLocation(showID: episode.showId, episodeID: id, trackID: target.episodeTrackID)
        case .artist, .releaseGroup, .recording:
            return nil
        }
    }

    // MARK: - Playing and re-pointing

    /// Plays the shown episode from one of its tracks (double-click, Return), or from the start.
    func play(from trackID: String?) {
        guard let episode else { return }
        onPlay?(episode, trackID)
    }

    /// Re-points an episode track to another library recording, or unmatches it (nil):
    /// the server moves the track's slice along. The tracklist is read again afterwards.
    func repoint(track id: String, to recordingID: String?) {
        trackError = nil
        let client = connection.client
        let previous = trackTask
        trackTask = Task {
            await previous?.value
            do {
                typealias Keys = Components.Schemas.RadioEpisodeTrackUpdate.CodingKeys
                if let recordingID {
                    _ = try await client.updateRadioEpisodeTrack(
                        path: .init(id: id), body: .json(.init(recordingId: recordingID))
                    ).ok
                } else {
                    _ = try await withExplicitNulls(Keys.recordingId) {
                        try await client.updateRadioEpisodeTrack(path: .init(id: id), body: .json(.init())).ok
                    }
                }
                loadEpisode()
                await episodeTask?.value
            } catch {
                guard !ServerConnection.isCancellation(error) else { return }
                trackError = String(localized: "Couldn’t change the entry.")
                connection.reportFailure(error)
            }
        }
    }

    // MARK: - Loading

    /// Reloads what is shown (window activation, reconnect); content stays meanwhile.
    func reload() {
        loadShows()
        loadShow()
        loadEpisode()
    }

    /// Waits for the loads in flight (tests).
    func settle() async {
        await navigateTask?.value
        await trackTask?.value
        await showsTask?.value
        await showTask?.value
        await episodeTask?.value
    }

    /// Records `target` as the window's location, showing the Radio view, and loads it.
    private func go(to target: RadioLocation, column: NavigationColumn) {
        let before = location
        navigation.go(to: .radio, column: column) { $0.radio = target }
        showChanges(from: before)
    }

    /// Loads what changed between `before` and the current location.
    func showChanges(from before: RadioLocation) {
        if location.showID != before.showID {
            show = nil
            episodes = []
            loadShow()
        }
        if location.episodeID != before.episodeID {
            episode = nil
            trackError = nil
            loadEpisode()
        }
    }

    private func loadShows() {
        showsTask?.cancel()
        if shows.isEmpty { showsPhase = .loading }
        let client = connection.client
        showsTask = Task {
            do {
                let shows = try await allPages { limit, offset in
                    let ok = try await client.listRadioShows(query: .init(limit: limit, offset: offset)).ok
                    return (try ok.body.json, ok.headers.xTotalCount)
                }
                guard !Task.isCancelled else { return }
                self.shows = shows
                showsPhase = .loaded
            } catch {
                guard !Task.isCancelled, !ServerConnection.isCancellation(error) else { return }
                showsPhase = .failed(String(localized: "Couldn’t load shows."))
                connection.reportFailure(error)
            }
        }
    }

    private func loadShow() {
        showTask?.cancel()
        guard let id = location.showID else {
            episodesPhase = .idle
            return
        }
        episodesPhase = .loading
        let client = connection.client
        showTask = Task {
            do {
                async let detail = client.getRadioShow(path: .init(id: id)).ok.body.json
                let episodes = try await allPages { limit, offset in
                    let ok = try await client.listRadioShowEpisodes(
                        path: .init(id: id), query: .init(limit: limit, offset: offset)
                    ).ok
                    return (try ok.body.json, ok.headers.xTotalCount)
                }
                let show = try await detail
                guard !Task.isCancelled, id == location.showID else { return }
                self.show = show
                self.episodes = episodes
                episodesPhase = .loaded
            } catch {
                guard !Task.isCancelled, !ServerConnection.isCancellation(error) else { return }
                episodesPhase = .failed(String(localized: "Couldn’t load episodes."))
                connection.reportFailure(error)
            }
        }
    }

    private func loadEpisode() {
        episodeTask?.cancel()
        guard let id = location.episodeID else {
            episodePhase = .idle
            return
        }
        episodePhase = .loading
        let client = connection.client
        episodeTask = Task {
            do {
                let episode = try await client.getRadioEpisode(path: .init(id: id)).ok.body.json
                guard !Task.isCancelled, id == location.episodeID else { return }
                self.episode = episode
                episodePhase = .loaded
            } catch {
                guard !Task.isCancelled, !ServerConnection.isCancellation(error) else { return }
                episodePhase = .failed(String(localized: "Couldn’t load the tracklist."))
                connection.reportFailure(error)
            }
        }
    }
}

// MARK: - What the rows show

extension Components.Schemas.RadioStation {
    var displayName: String {
        switch self {
        case .nts: "NTS"
        }
    }
}

enum RadioFormat {
    /// "14 Mar 2025".
    static func day(_ date: Date?) -> String? {
        date?.formatted(.dateTime.day().month(.abbreviated).year())
    }

    /// "14 Mar 2025 · London".
    static func episodeMeta(_ episode: Components.Schemas.RadioEpisodeRead) -> String {
        [day(episode.broadcastAt), episode.location].compactMap { $0?.isEmpty == false ? $0 : nil }
            .joined(separator: " · ")
    }

    /// "31 entries · 2:00:00 · 22 matched".
    static func tracklistMeta(_ episode: Components.Schemas.RadioEpisodeDetail) -> String {
        let count = episode.tracks.count
        let matched = episode.tracks.filter { $0.recording != nil }.count
        return [
            count == 1 ? String(localized: "1 entry") : String(localized: "\(count) entries"),
            LibraryFormat.duration(ms: episode.durationMs),
            String(localized: "\(matched) matched"),
        ]
        .compactMap(\.self).joined(separator: " · ")
    }

    /// The episode track's time in the episode: "28:02", "~58:40" when estimated; "" without one.
    static func time(_ track: Components.Schemas.RadioEpisodeTrackRead) -> String {
        guard let time = LibraryFormat.duration(ms: track.startMs) else { return "" }
        return track.offsetIsEstimate ? "~" + time : time
    }

    /// The state column: "in library", "only this excerpt", "not matched", plus
    /// " · est. time" for an estimated time. "in library" says whether the library plays
    /// it from a file of its own.
    static func state(_ track: Components.Schemas.RadioEpisodeTrackRead) -> String {
        let state: String =
            switch track.state {
            case .inLibrary:
                track.libraryPlayback != nil ? String(localized: "in library") : String(localized: "in library, no file")
            case .excerptOnly: String(localized: "only this excerpt")
            case .notMatched: String(localized: "not matched")
            }
        return track.offsetIsEstimate && track.startMs != nil ? state + String(localized: " · est. time") : state
    }

    /// The row tooltip.
    static func help(_ track: Components.Schemas.RadioEpisodeTrackRead) -> String {
        switch track.state {
        case .inLibrary:
            track.libraryPlayback != nil
                ? String(localized: "Matched to a library recording that plays from its own file")
                : String(localized: "Matched to a library recording with no file of its own")
        case .excerptOnly: String(localized: "Matched to a recording known only from radio")
        case .notMatched: String(localized: "Not matched")
        }
    }
}
