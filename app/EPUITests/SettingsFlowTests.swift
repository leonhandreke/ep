import XCTest

/// The server's repositories in Settings: each one the server lists, and Scan.
final class SettingsFlowTests: EPUITestCase {
    func testRepositoriesAreListedAndScanSaysWhatItQueued() async throws {
        let listed = try await Harness.get("repositories") as? [[String: Any]]
        let names = try XCTUnwrap(listed?.compactMap { $0["name"] as? String })
        XCTAssertTrue(names.contains("rips"), "the seed has no repository rips")
        let app = try launchConnected()
        app.typeKey(",", modifierFlags: .command)
        let settings = app.window(containing: "settings.serverURL")
        for name in names {
            waitFor(settings.element("settings.repository.\(name)"))
        }
        waitForText("managed", in: settings.element("settings.repository.library.role"))

        // rips (not watched) has nothing in it: a scan queues nothing, and says so.
        settings.element("settings.repository.rips.scan").click()
        waitForText("Nothing new to import", in: settings.element("settings.repository.rips.status"))
    }
}
