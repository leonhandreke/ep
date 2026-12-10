import AppKit
import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

/// A main window's state and actions (`WindowModel`), without its views.
@Suite(.timeLimit(.minutes(1)))
struct WindowModelTests {
    private func makeWindow(_ connection: ServerConnection) -> WindowModel {
        WindowModel(
            connection: connection,
            player: Player(connection: connection, engine: StubEngine(), tickInterval: .seconds(3600)),
            playlists: PlaylistStore(connection: connection), imports: ImportStore(connection: connection))
    }

    @Test func eachWindowKeepsItsOwnState() async {
        let connection = await stubConnection(StubServer())
        let one = makeWindow(connection)
        let two = makeWindow(connection)
        one.navigation.show(section: .radio)
        one.openImports()
        one.openSearch()

        #expect(one.section == .radio && two.section == .library)
        #expect(one.sheet != nil && two.sheet == nil)
        #expect(one.searchOpen && !two.searchOpen)
        #expect(one.navigation !== two.navigation && one.details.artist !== two.details.artist)
        #expect(one.id != two.id)
    }

    @Test func aTagOpensTheSearchFilteredToItWithNothingTyped() async {
        let window = makeWindow(await stubConnection(StubServer()))
        window.search.update("bjork")
        window.showTag(Components.Schemas.TagRead(count: 2, id: "t1", name: "icelandic"))
        #expect(window.searchOpen && window.search.query.isEmpty && window.search.tag?.id == "t1")

        window.openSearch()  // already open: the filter stays
        #expect(window.search.tag?.id == "t1")
        window.searchOpen = false
        window.openSearch()  // opened anew: unfiltered
        #expect(window.search.tag == nil)
    }

    @Test func newEntityOutsideTheLibraryStartsWithoutACredit() async throws {
        let window = makeWindow(await stubConnection(StubServer()))
        window.navigation.show(section: .radio)
        window.newEntity(.album)
        guard case .create(let kinds, let name, let credit)? = window.sheet?.kind else {
            Issue.record("no create sheet")
            return
        }
        #expect(kinds == [.album] && name.isEmpty && credit.isEmpty)
    }

    @Test func aCancelledPlaylistPromptClosesWithoutAChange() async {
        let server = StubServer()
        let window = makeWindow(await stubConnection(server))
        let prompt = PlaylistNamePrompt(purpose: .create(adding: nil))
        window.askPlaylistName(prompt)
        #expect(window.playlistNamePrompt?.id == prompt.id)
        let before = server.requests.count

        window.answer(prompt, name: nil)
        #expect(window.playlistNamePrompt == nil)
        #expect(server.requests.count == before)
    }

    /// `GET /api/server` with sharing on or off.
    private static func server(sharing: Bool) -> String {
        Fixtures.server.replacingOccurrences(of: #""sharing": false"#, with: #""sharing": \#(sharing)"#)
    }

    @Test func copyPublicLinkCopiesTheLinkTheServerMakes() async throws {
        let server = StubServer([
            "/api/server": Self.server(sharing: true),
            "/api/share-links/album/g1": #"{"url": "https://ep.example/share/album/g1"}"#,
        ])
        let window = makeWindow(await stubConnection(server))
        let pasteboard = NSPasteboard.withUniqueName()
        defer { pasteboard.releaseGlobally() }
        window.pasteboard = pasteboard
        #expect(window.canShare)

        await window.copyPublicLink(.album, id: "g1")
        #expect(server.count("/api/share-links/album/g1") == 1)
        #expect(pasteboard.string(forType: .string) == "https://ep.example/share/album/g1")
    }

    @Test func sharingTurnedOffOnTheServerTakesCopyPublicLinkAway() async throws {
        let server = StubServer()
            .on("/api/server", replies: [(.ok, Self.server(sharing: true)), (.ok, Self.server(sharing: false))])
            .on("/api/share-links/track/r1", json: #"{"detail": "sharing is off"}"#, status: .conflict)
        let window = makeWindow(await stubConnection(server))
        let pasteboard = NSPasteboard.withUniqueName()
        defer { pasteboard.releaseGlobally() }
        window.pasteboard = pasteboard
        #expect(window.canShare)

        await window.copyPublicLink(.track, id: "r1")
        #expect(!window.canShare)  // the server was asked again
        #expect(pasteboard.string(forType: .string) == nil)
    }

    @Test func withoutSharingThereIsNoPublicLink() async {
        let window = makeWindow(await stubConnection(StubServer(["/api/server": Fixtures.server])))
        #expect(!window.canShare)
    }
}
