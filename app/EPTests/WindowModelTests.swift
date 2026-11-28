import EPAPI
import Foundation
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
        let connection = await stubConnection(methodRouted([:]))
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
        let window = makeWindow(await stubConnection(methodRouted([:])))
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
        let window = makeWindow(await stubConnection(methodRouted([:])))
        window.navigation.show(section: .radio)
        window.newEntity(.album)
        guard case .create(let kinds, let name, let credit)? = window.sheet?.kind else {
            Issue.record("no create sheet")
            return
        }
        #expect(kinds == [.album] && name.isEmpty && credit.isEmpty)
    }

    @Test func aCancelledPlaylistPromptClosesWithoutAChange() async {
        let transport = methodRouted([:])
        let window = makeWindow(await stubConnection(transport))
        let prompt = PlaylistNamePrompt(purpose: .create(adding: nil))
        window.askPlaylistName(prompt)
        #expect(window.playlistNamePrompt?.id == prompt.id)
        let before = transport.requests.count

        window.answer(prompt, name: nil)
        #expect(window.playlistNamePrompt == nil)
        #expect(transport.requests.count == before)
    }
}
