import XCTest

/// Dragging tracks onto a playlist in the playlists column: an item of another playlist,
/// and what the player bar shows (by its cover); items still reorder by drag.
final class PlaylistFlowTests: EPUITestCase {
    func testDragATrackOntoAPlaylist() async throws {
        let app = try launchConnected()
        app.element("toolbar.section").radioButtons["Playlists"].click()
        let nightDrive = waitFor(app.row("playlists", id: Seed.nightDrivePlaylist))

        // A second playlist to drag to.
        app.element("playlists.new").click()
        waitFor(app.element("playlistName.field")).typeText("Drop test\n")
        let dropTest = waitFor(app.row("playlists", id: try await playlistID(named: "Drop test")))

        // Night drive's first item (Jóga on Homogenic) onto it.
        let night = try await Harness.get("playlists/\(Seed.nightDrivePlaylist)") as? [String: Any]
        let items = try XCTUnwrap(night?["items"] as? [[String: Any]])
        let joga = try XCTUnwrap(items.first?["id"] as? String)
        nightDrive.click()
        let jogaRow = waitFor(app.row("playlistItems", id: joga))
        jogaRow.press(forDuration: 0.6, thenDragTo: dropTest)
        try await waitForItems(in: "Drop test", titles: ["Jóga"])

        // Night drive takes no drop of its own items: still three.
        jogaRow.press(forDuration: 0.6, thenDragTo: nightDrive)
        try await Task.sleep(for: .seconds(1))
        let after = try await Harness.get("playlists/\(Seed.nightDrivePlaylist)") as? [String: Any]
        XCTAssertEqual((after?["items"] as? [Any])?.count, 3)

        // What plays (Night drive's loose track), dragged from the player bar.
        let loose = try XCTUnwrap(items.last?["id"] as? String)
        waitFor(app.row("playlistItems", id: loose)).doubleClick()
        let title = waitFor(app.element("player.bar").element("player.title"))
        waitForText("Loose Tone", in: title)
        // By the cover, left of the title.
        let cover = title.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0.5)).withOffset(
            CGVector(dx: -30, dy: 0))
        cover.press(forDuration: 0.6, thenDragTo: dropTest.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)))
        try await waitForItems(in: "Drop test", titles: ["Jóga", "Loose Tone"])

        // Inside its playlist an item still reorders: Loose Tone above Jóga.
        let middle = CGVector(dx: 0.5, dy: 0.5)
        waitFor(app.row("playlistItems", id: loose)).coordinate(withNormalizedOffset: middle).press(
            forDuration: 0.6, thenDragTo: jogaRow.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.1)))
        try await waitForItems(in: "Night drive", titles: ["Loose Tone", "Jóga", "Ever New"])
    }

    /// The playlist named `name`, once the server has it.
    private func playlistID(named name: String) async throws -> String {
        for _ in 0..<20 {
            let playlists = try await Harness.get("playlists") as? [[String: Any]] ?? []
            if let id = playlists.first(where: { $0["name"] as? String == name })?["id"] as? String { return id }
            try await Task.sleep(for: .milliseconds(250))
        }
        throw HarnessError("No playlist \(name)")
    }

    /// Waits until the playlist named `name` has these items, by title, on the server.
    private func waitForItems(in name: String, titles: [String]) async throws {
        var found: [String] = []
        for _ in 0..<20 {
            let playlists = try await Harness.get("playlists") as? [[String: Any]] ?? []
            if let id = playlists.first(where: { $0["name"] as? String == name })?["id"] as? String {
                let detail = try await Harness.get("playlists/\(id)") as? [String: Any]
                found = (detail?["items"] as? [[String: Any]] ?? []).compactMap { $0["title"] as? String }
                if found == titles { return }
            }
            try await Task.sleep(for: .milliseconds(250))
        }
        XCTFail("\(name) has \(found), not \(titles)")
    }
}
