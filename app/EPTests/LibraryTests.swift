import EPAPI
import Foundation
import HTTPTypes
import OpenAPIRuntime
import Testing

@testable import EP

/// A paged list of artists: `names` in order, answered a page (`limit`/`offset` of the
/// request) at a time; `/api/artists/position` from `position` (path query → JSON).
nonisolated func pagedArtists(_ names: [String], position: [String: String] = [:]) -> StubServer {
    StubServer()
        .on("/api/artists/position") { request in
            let key = URLComponents(string: request.target)?.query ?? ""
            guard let json = position.first(where: { key.contains($0.key) })?.value else { return .notFound }
            return .json(json)
        }
        .on("/api/artists") { request in
            let offset = Int(request.query("offset") ?? "0")!, limit = Int(request.query("limit") ?? "100")!
            let page = names.enumerated().dropFirst(offset).prefix(limit).map { LibraryFixtures.artist("a\($0)", $1) }
            return .json("[\(page.joined(separator: ","))]", total: names.count)
        }
}

/// JSON for the generated types, with only the fields a test cares about varying.
nonisolated enum LibraryFixtures {
    static let stamp = #""created_at": "2026-11-01T12:00:00.000Z", "updated_at": "2026-11-01T12:00:00.000Z""#

    static func credit(_ id: String, _ name: String, artists: [String]) -> String {
        let names = artists.map { #"{"artist_id": "\#($0)", "credited_name": "\#(name)", "join_phrase": ""}"# }
        return #"{"id": "\#(id)", "name": "\#(name)", "names": [\#(names.joined(separator: ","))]}"#
    }

    static func artist(_ id: String, _ name: String) -> String {
        #"{"id": "\#(id)", \#(stamp), "mbid": null, "name": "\#(name)", "sort_name": "\#(name)", "disambiguation": "", "type": null, "has_note": false, "link": "[[artist:\#(id)|\#(name)]]"}"#
    }

    static func artistDetail(
        _ id: String, _ name: String, releaseGroups: Int = 1, loose: Int = 0, appearances: Int = 0,
        radioOnlyReleaseGroups: Int = 0, radioOnlyLoose: Int = 0, radioOnlyAppearances: Int = 0, radioOnly: Bool = false
    ) -> String {
        #"{"id": "\#(id)", \#(stamp), "mbid": null, "name": "\#(name)", "sort_name": "\#(name)", "disambiguation": "", "type": null, "counts": {"release_groups": \#(releaseGroups), "loose_recordings": \#(loose), "appearances": \#(appearances), "radio_only_release_groups": \#(radioOnlyReleaseGroups), "radio_only_loose_recordings": \#(radioOnlyLoose), "radio_only_appearances": \#(radioOnlyAppearances), "radio_episodes": 0}, "radio_only": \#(radioOnly), "has_note": false, "link": "l"}"#
    }

    static func releaseGroup(_ id: String, _ title: String, artist: String) -> String {
        #"{"id": "\#(id)", \#(stamp), "mbid": null, "release_mbid": null, "title": "\#(title)", "artist_credit": \#(credit("c-" + artist, "A", artists: [artist])), "type": "album", "date": "1997-09-22", "barcode": null, "cover_url": null, "has_note": false, "link": "l"}"#
    }

    /// An album as an artist's lists return it (`ArtistReleaseGroupRead`).
    static func artistReleaseGroup(_ id: String, _ title: String, artist: String, radioOnly: Bool = false) -> String {
        #"{"id": "\#(id)", \#(stamp), "mbid": null, "release_mbid": null, "title": "\#(title)", "artist_credit": \#(credit("c-" + artist, "A", artists: [artist])), "type": "album", "date": "1997-09-22", "barcode": null, "cover_url": null, "has_note": false, "link": "l", "radio_only": \#(radioOnly)}"#
    }

    static func releaseGroupDetail(_ id: String, _ title: String, artist: String) -> String {
        #"{"id": "\#(id)", \#(stamp), "mbid": null, "release_mbid": null, "title": "\#(title)", "artist_credit": \#(credit("c-" + artist, "A", artists: [artist])), "type": "album", "date": "1997-09-22", "barcode": null, "track_count": 1, "disc_count": 1, "length_ms": 4000, "play_states": {"file": 1, "slice": 0, "radio_excerpt": 0, "file_missing": 0, "link_only": 0, "no_source": 0}, "link_kinds": [], "cover_url": null, "has_note": false, "link": "l", "radio_only": false}"#
    }

    static func playability(_ state: String, link: String? = nil) -> String {
        let linkJSON = link.map { #"{"source_id": "s", "kind": "\#($0)", "url": "https://x"}"# } ?? "null"
        return
            #"{"state": "\#(state)", "playback": null, "episode_track": null, "link": \#(linkJSON), "missing_file_source_id": null}"#
    }

    static func recording(
        _ id: String, _ title: String, credit: String, playedOnRadio: Bool = false, inPlaylist: Bool = false
    ) -> String {
        #"{"id": "\#(id)", \#(stamp), "mbid": null, "title": "\#(title)", "artist_credit": \#(credit), "length_ms": 245000, "preferred_source_id": null, "has_note": false, "played_on_radio": \#(playedOnRadio), "in_playlist": \#(inPlaylist), "link": "[[recording:\#(id)|\#(title)]]"}"#
    }

    static func track(
        _ id: String, _ title: String, releaseGroup: String, artist: String, state: String = "file",
        link: String? = nil, credit: String? = nil, playedOnRadio: Bool = false, inPlaylist: Bool = false
    ) -> String {
        let credit = credit ?? Self.credit("c-\(artist)", "A", artists: [artist])
        let recording = recording(
            "r-" + id, title, credit: credit, playedOnRadio: playedOnRadio, inPlaylist: inPlaylist)
        return
            #"{"id": "\#(id)", \#(stamp), "release_group_id": "\#(releaseGroup)", "disc": 1, "position": 1, "title": null, "recording": \#(recording), "playability": \#(playability(state, link: link))}"#
    }
}

private typealias F = LibraryFixtures

private func connection(_ transport: some ClientTransport) -> ServerConnection {
    ServerConnection(serverURL: URL(string: "http://ep.test")!, transport: transport)
}

private func queries(_ server: StubServer, path: String) -> [String] {
    server.requests.map(\.target).filter { $0.hasPrefix(path + "?") || $0 == path }
}

@Suite(.timeLimit(.minutes(1)))
struct ArtistListTests {
    @Test func filterIsDebouncedAndOnlyTheLastQueryRuns() async throws {
        let server = StubServer(["/api/artists": "[\(F.artist("a1", "Björk"))]"])
        let list = ArtistList(connection: connection(server), debounce: .milliseconds(50))

        list.setFilter("b")
        list.setFilter("bj")
        list.setFilter("bjo")
        await list.pendingLoad?.value

        let sent = queries(server, path: "/api/artists")
        #expect(sent.count == 1)
        #expect(sent.first?.contains("q=bjo") == true)
        #expect(list.artist(at: 0)?.name == "Björk")
        #expect(list.total == 1)
        #expect(list.phase == .loaded)
    }

    @Test func theTotalGivesEveryRowAndARowLoadsItsPage() async throws {
        let server = pagedArtists(["A", "B", "C", "D", "E"])
        let list = ArtistList(connection: connection(server), pageSize: 2)
        list.reload()
        await list.pendingLoad?.value
        #expect(list.total == 5)
        #expect(list.artist(at: 1)?.name == "B")
        #expect(list.artist(at: 4) == nil)

        list.loadPage(containing: 4)
        await list.pendingLoad?.value
        #expect(list.artist(at: 4)?.name == "E")
        #expect(list.artist(at: 2) == nil)  // only the page that was needed
        #expect(queries(server, path: "/api/artists").count == 2)
    }

    @Test func aFailedReloadKeepsWhatIsShown() async throws {
        let server = StubServer(["/api/artists": "[\(F.artist("a1", "Björk"))]"])
        let list = ArtistList(connection: connection(server))
        list.reload()
        await list.pendingLoad?.value

        let failing = ArtistList(connection: connection(StubTransport { _ in throw URLError(.cannotConnectToHost) }))
        failing.reload()
        await failing.pendingLoad?.value
        #expect(failing.total == 0)
        if case .failed = failing.phase {} else { Issue.record("expected failed, got \(failing.phase)") }
        #expect(list.total == 1)
    }

    @Test func typeToSelectAsksTheServerAndLoadsThatPage() async throws {
        let names = ["Arca", "Autechre", "Beatles, The", "Björk", "Can"]
        let server = pagedArtists(names, position: ["sort_name=bjo": #"{"offset": 3, "id": "a3"}"#])
        let list = ArtistList(connection: connection(server), pageSize: 2)
        list.reload()
        await list.pendingLoad?.value

        #expect(await list.artistID(atOrAfter: "bjo") == "a3")
        #expect(list.artist(at: 3)?.name == "Björk")
        #expect(await list.artistID(atOrAfter: "zz") == nil)  // past the end: not found here
    }

    @Test func revealLoadsThePageOfAnArtistBeyondTheLoadedOnes() async throws {
        let names = ["A", "B", "C", "D", "E"]
        let server = pagedArtists(names, position: ["id=a4": #"{"offset": 4, "id": "a4"}"#])
        let list = ArtistList(connection: connection(server), pageSize: 2)
        list.setFilter("x")
        list.setIncludeRadioOnly(true)
        await list.pendingLoad?.value

        #expect(await list.reveal("a1") == 1)  // loaded: no request
        #expect(await list.reveal("a4") == 4)
        #expect(list.artist(at: 4)?.id == "a4")
        let lookups = queries(server, path: "/api/artists/position")
        #expect(lookups.count == 1)
        // The same list as shown: filter and radio-only toggle.
        #expect(lookups.first?.contains("q=x") == true && lookups.first?.contains("include_radio_only=true") == true)
        #expect(await list.reveal("hidden") == nil)  // 404: the filter leaves it out
    }
}

@Suite(.timeLimit(.minutes(1)))
struct PagingTests {
    @Test func allPagesLoadsUntilTheTotal() async throws {
        var offsets: [Int] = []
        let items = try await allPages(pageSize: 2) { limit, offset in
            offsets.append(offset)
            return (Array(offset..<min(offset + limit, 5)), 5)
        }
        #expect(items == [0, 1, 2, 3, 4])
        #expect(offsets == [0, 2, 4])
    }
}

@Suite(.timeLimit(.minutes(1)))
struct LibraryBrowserTests {
    static let routes: [String: String] = [
        "/api/artists/a1": F.artistDetail("a1", "Björk"),
        "/api/artists/a1/release-groups": "[\(F.artistReleaseGroup("g1", "Homogenic", artist: "a1"))]",
        "/api/release-groups/g1": F.releaseGroupDetail("g1", "Homogenic", artist: "a1"),
        "/api/release-groups/g1/tracks": "[\(F.track("t1", "Jóga", releaseGroup: "g1", artist: "a1"))]",
        "/api/tracks/t1": F.track("t1", "Jóga", releaseGroup: "g1", artist: "a1"),
    ]

    @Test func selectionLoadsLeftToRight() async throws {
        let server = StubServer(Self.routes)
        let browser = LibraryBrowser(connection: connection(server))

        browser.select(artist: "a1")
        await browser.settle()
        #expect(browser.artist?.name == "Björk")
        #expect(browser.releaseGroups.map(\.title) == ["Homogenic"])
        #expect(browser.releaseGroupsPhase == .loaded)
        #expect(browser.tracksPhase == .idle)

        browser.select(album: .releaseGroup("g1"))
        await browser.settle()
        #expect(browser.releaseGroup?.title == "Homogenic")
        #expect(browser.tracks.map(\.title) == ["Jóga"])

        browser.select(track: "t1")
        #expect(browser.selectedTrack?.title == "Jóga")

        // A new artist clears the album and its tracks.
        browser.select(artist: "a2")
        #expect(browser.location == LibraryLocation(artistID: "a2"))
        #expect(browser.tracks.isEmpty)
    }

    @Test func aFeaturedArtistListsTheAlbumsItAppearsOn() async throws {
        let server = StubServer(
            Self.routes.merging([
                "/api/artists/a2": F.artistDetail("a2", "Rhye", releaseGroups: 0, appearances: 1),
                "/api/artists/a2/release-groups": "[]",
                "/api/artists/a2/appearances": "[\(F.artistReleaseGroup("g1", "Homogenic", artist: "a1"))]",
            ]) { $1 }
        )
        let browser = LibraryBrowser(connection: connection(server))

        browser.select(artist: "a2")
        await browser.settle()
        #expect(browser.releaseGroups.isEmpty)
        #expect(browser.appearances.map(\.title) == ["Homogenic"])
        browser.select(album: .releaseGroup("g1"))
        await browser.settle()
        #expect(browser.tracks.map(\.title) == ["Jóga"])

        // An artist that appears on nothing does not ask.
        browser.select(artist: "a1")
        await browser.settle()
        #expect(browser.appearances.isEmpty)
        #expect(queries(server, path: "/api/artists/a1/appearances").isEmpty)
    }

    @Test func aRadioOnlyArtistListsItsRadioOnlyAlbumsAppearancesAndLooseTracks() async throws {
        let loose = PlaylistFixtures.playableRecording("r9", "Heard once", playability: F.playability("radio_excerpt"))
        let server = StubServer(
            Self.routes.merging([
                "/api/artists/a3": F.artistDetail(
                    "a3", "Floating Points", releaseGroups: 0, radioOnlyReleaseGroups: 1, radioOnlyLoose: 1,
                    radioOnlyAppearances: 1, radioOnly: true
                ),
                "/api/artists/a3/release-groups":
                    "[\(F.artistReleaseGroup("g3", "Promises", artist: "a3", radioOnly: true))]",
                "/api/artists/a3/appearances":
                    "[\(F.artistReleaseGroup("g4", "Elaenia", artist: "a1", radioOnly: true))]",
                "/api/artists/a3/recordings": "[\(loose)]",
            ]) { $1 }
        )
        let browser = LibraryBrowser(connection: connection(server))

        browser.select(artist: "a3")
        await browser.settle()
        #expect(browser.releaseGroups.map(\.title) == ["Promises"])
        #expect(browser.releaseGroups.first?.radioOnly == true)
        #expect(browser.appearances.map(\.title) == ["Elaenia"])
        #expect(browser.artist?.counts.shownLooseRecordings == 1)
        browser.select(album: .looseTracks)
        await browser.settle()
        #expect(browser.tracks.map(\.title) == ["Heard once"])

        // Whatever the artists column's radio-only toggle says: the artist's lists always
        // include the radio-only ones.
        for path in ["/api/artists/a3/release-groups", "/api/artists/a3/appearances", "/api/artists/a3/recordings"] {
            #expect(queries(server, path: path).allSatisfy { $0.contains("include_radio_only=true") })
            #expect(!queries(server, path: path).isEmpty)
        }
    }

    @Test func historyGoesBackAndForwardAndForgetsForwardOnANewPath() async throws {
        let server = StubServer(Self.routes)
        var now = ContinuousClock.now
        let browser = LibraryBrowser(connection: connection(server), clock: { now })

        browser.select(artist: "a1")
        now += .seconds(2)
        browser.select(album: .releaseGroup("g1"))
        browser.select(track: "t1")  // not a history entry of its own
        await browser.settle()
        #expect(browser.canGoBack && !browser.canGoForward)

        browser.goBack()
        #expect(browser.location == LibraryLocation(artistID: "a1"))
        browser.goForward()
        #expect(browser.location == LibraryLocation(artistID: "a1", album: .releaseGroup("g1"), trackID: "t1"))
        await browser.settle()
        #expect(browser.tracks.count == 1)

        browser.goBack()
        browser.goBack()
        #expect(browser.location == LibraryLocation())
        #expect(!browser.canGoBack)
        browser.select(artist: "a2")
        #expect(!browser.canGoForward)
    }

    /// A note saved or deleted in a panel flips the icon of the rows that show it.
    @Test func aSavedNoteShowsOnItsRowsWithoutAReload() async throws {
        let server = StubServer(Self.routes)
        let browser = LibraryBrowser(connection: connection(server))
        browser.select(artist: "a1")
        browser.select(album: .releaseGroup("g1"))
        await browser.settle()
        let requests = server.requests.count
        let row = try #require(browser.tracks.first)
        #expect(!row.hasNote)

        browser.setHasNote(true, for: EntityRef(type: .recording, id: row.recordingID))
        browser.setHasNote(true, for: EntityRef(type: .releaseGroup, id: "g1"))
        #expect(browser.tracks.first?.hasNote == true)
        #expect(browser.releaseGroups.first { $0.id == "g1" }?.hasNote == true)
        #expect(server.requests.count == requests)
    }

    /// One history per window across both views: Back from the Library after following a
    /// link out of the Radio view returns to the Radio view where it was.
    @Test func backReturnsToTheRadioViewALinkWasFollowedFrom() async throws {
        let connection = connection(StubServer(Self.routes))
        let navigation = WindowNavigation()
        let browser = LibraryBrowser(connection: connection, navigation: navigation)
        let radio = RadioBrowser(connection: connection, navigation: navigation)

        navigation.show(section: .radio)
        radio.select(show: "s1")
        radio.select(track: "e1")
        browser.navigate(to: .artist("a1"))
        await browser.settle()
        #expect(navigation.location.section == .library && browser.location.artistID == "a1")

        navigation.goBack()
        #expect(navigation.location.section == .radio)
        #expect(radio.location == RadioLocation(showID: "s1", trackID: "e1"))
        navigation.goBack()
        navigation.goBack()
        #expect(navigation.location.section == .library && !navigation.canGoBack)
        navigation.goForward()
        #expect(navigation.location.section == .radio && radio.location.showID == nil)
    }

    @Test func quickChangesInOneColumnCoalesce() {
        var history = NavigationHistory<LibraryLocation>()
        let start = ContinuousClock.now
        history.push(LibraryLocation(artistID: "a1"), column: .artist, at: start)
        history.push(LibraryLocation(artistID: "a2"), column: .artist, at: start + .milliseconds(100))
        history.push(LibraryLocation(artistID: "a3"), column: .artist, at: start + .milliseconds(200))
        #expect(history.entries.count == 2)
        history.push(LibraryLocation(artistID: "a4"), column: .artist, at: start + .seconds(5))
        #expect(history.entries.map(\.artistID) == [nil, "a3", "a4"])
    }

    @Test func navigateResolvesTheArtistAlbumTrackPath() async throws {
        let recording = F.recording(
            "r1", "Jóga", credit: F.credit("c-a1", "Björk", artists: ["a1"])
        ).dropLast()
        let onAlbum = """
            \(recording), "playability": \(F.playability("file")), "tracks": [{"id": "t1", \(F.stamp), "disc": 1,
              "position": 2, "title": null, "release_group": \(F.releaseGroup("g1", "Homogenic", artist: "a1"))}]}
            """
        let loose = """
            \(F.recording("r2", "Demo", credit: F.credit("c-a1", "Björk", artists: ["a1"])).dropLast()),
              "playability": \(F.playability("link_only", link: "soundcloud")), "tracks": []}
            """
        var routes = Self.routes
        routes["/api/recordings/r1"] = onAlbum
        routes["/api/recordings/r2"] = loose
        let browser = LibraryBrowser(connection: connection(StubServer(routes)))

        #expect(
            try await browser.resolve(.track("t1")) == .init(artistID: "a1", album: .releaseGroup("g1"), trackID: "t1"))
        #expect(
            try await browser.resolve(.recording("r1"))
                == .init(artistID: "a1", album: .releaseGroup("g1"), trackID: "t1"))
        #expect(
            try await browser.resolve(.recording("r2")) == .init(artistID: "a1", album: .looseTracks, trackID: "r2"))

        browser.navigate(to: .track("t1"))
        await browser.settle()
        #expect(browser.location == LibraryLocation(artistID: "a1", album: .releaseGroup("g1"), trackID: "t1"))
        #expect(browser.tracks.first?.id == "t1")
        #expect(browser.canGoBack)
    }

    @Test func aFailedNavigationLeavesTheLocationAndReportsUnreachable() async throws {
        let server = StubServer(["/api/server": Fixtures.server])
        server.fallback = { _ in throw URLError(.cannotConnectToHost) }
        let connection = connection(server)
        await connection.connect()
        let browser = LibraryBrowser(connection: connection)

        browser.navigate(to: .track("t1"))
        await browser.settle()
        #expect(browser.location == LibraryLocation())
        #expect(!connection.isConnected)
    }
}

@Suite(.timeLimit(.minutes(1)))
struct TrackRowTests {
    /// A row from a track decoded by the generated client (its date decoding).
    private func row(
        _ state: String, link: String? = nil, credit: String? = nil, playedOnRadio: Bool = false,
        inPlaylist: Bool = false
    ) async throws -> TrackRow {
        let json = F.track(
            "t", "T", releaseGroup: "g", artist: "a", state: state, link: link, credit: credit,
            playedOnRadio: playedOnRadio, inPlaylist: inPlaylist)
        let client = Client.ep(serverURL: URL(string: "http://ep.test")!, transport: StubTransport(json: json))
        let track = try await client.getTrack(path: .init(id: "t")).ok.body.json
        return TrackRow(track: track, albumCreditID: "c-a")
    }

    @Test func everyPlayStateMapsToItsNoteAndTreatment() async throws {
        #expect(try await row("file").note == nil)
        #expect(try await row("slice").note == nil)
        #expect(try await row("radio_excerpt").note?.text == "only in a radio episode")
        #expect(try await row("link_only", link: "bandcamp").note?.text == "Bandcamp link")
        #expect(try await row("no_source").note?.text == "no source")
        let missing = try await row("file_missing")
        #expect(missing.note == TrackRow.Note(text: "file missing", isDanger: true))
        #expect(missing.isDimmed && !missing.isItalic)
        #expect(try await row("no_source").isItalic)
        #expect(try await row("file").isDimmed == false)
        #expect(Components.Schemas.PlayState.allCases.filter(\.plays) == [.file, .slice, .radioExcerpt])
    }

    @Test func aDifferingCreditFillsTheNoteColumn() async throws {
        let featuring = F.credit("c-feat", "Björk feat. Mark Bell", artists: ["a", "b"])
        #expect(
            try await row("file", credit: featuring).note
                == TrackRow.Note(text: "Björk feat. Mark Bell", isCredit: true))
        // The state wins over the credit.
        #expect(try await row("no_source", credit: featuring).note?.text == "no source")
    }

    @Test func theRecordingsRadioAndPlaylistFlagsGiveTheMarkers() async throws {
        let plain = try await row("file")
        #expect(!plain.playedOnRadio && !plain.inPlaylist && !plain.hasNote)
        #expect(try await row("file", playedOnRadio: true).playedOnRadio)
        let listed = try await row("file", inPlaylist: true)
        #expect(listed.inPlaylist && !listed.playedOnRadio)
    }

    @Test func formatsYearsAndLengths() {
        #expect(Format.year("1997-09-22") == "1997")
        #expect(Format.year(nil) == nil)
        #expect(Format.duration(ms: 245_000) == "4:05")
        #expect(Format.duration(ms: 3_723_000) == "1:02:03")
    }
}

/// The first launch: nothing in the library and no radio (the main window's empty state).
@Suite(.timeLimit(.minutes(1)))
struct EmptyLibraryTests {
    @Test func anEmptyServerIsAnEmptyLibrary() throws {
        let decode = { (json: String) in
            try JSONDecoder().decode(Components.Schemas.LibraryCountsRead.self, from: Data(json.utf8))
        }
        let empty =
            #"{"artists": 0, "radio_only_artists": 0, "release_groups": 0, "radio_only_release_groups": 0, "recordings": 0, "tracks": 0, "radio_shows": 0, "radio_episodes": 0}"#
        #expect(try decode(empty).isEmptyLibrary)
        #expect(
            try !decode(empty.replacingOccurrences(of: #""radio_shows": 0"#, with: #""radio_shows": 1"#)).isEmptyLibrary
        )
    }
}
