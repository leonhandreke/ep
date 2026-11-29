import Foundation
import Testing

@testable import EP

@Suite(.timeLimit(.minutes(1)))
struct AppSettingsTests {
    /// A defaults domain of the test's own, emptied before and after (cfprefsd keeps an
    /// empty file per domain, so the name is fixed rather than unique per run).
    private func withScratchDefaults(test: String = #function, _ body: (UserDefaults) -> Void) {
        let name = "de.ndreke.ep.debug.tests.\(test.prefix { $0 != "(" })"
        let defaults = UserDefaults(suiteName: name)!
        defaults.removePersistentDomain(forName: name)
        defer { defaults.removePersistentDomain(forName: name) }
        body(defaults)
    }

    @Test func defaultsToLocalhostAndPersistsChanges() {
        withScratchDefaults { defaults in
            let settings = AppSettings(defaults: defaults, environment: [:])
            #expect(settings.serverURL.absoluteString == "http://localhost:8000")
            #expect(!settings.isServerURLOverridden)

            settings.serverURL = URL(string: "http://ep.local:7710")!
            #expect(
                AppSettings(defaults: defaults, environment: [:]).serverURL.absoluteString == "http://ep.local:7710")
        }
    }

    @Test func environmentOverridesWithoutPersisting() {
        withScratchDefaults { defaults in
            let settings = AppSettings(defaults: defaults, environment: ["EP_SERVER_URL": "http://127.0.0.1:18000"])
            #expect(settings.serverURL.absoluteString == "http://127.0.0.1:18000")
            #expect(settings.isServerURLOverridden)

            settings.serverURL = URL(string: "http://elsewhere:1")!
            #expect(defaults.string(forKey: AppSettings.serverURLKey) == nil)
        }
    }

    @Test func parsesTypedAddresses() {
        #expect(AppSettings.parseServerURL("ep.local:7710")?.absoluteString == "http://ep.local:7710")
        #expect(AppSettings.parseServerURL(" https://ep.example/ ")?.absoluteString == "https://ep.example")
        #expect(AppSettings.parseServerURL("ftp://ep.local") == nil)
        #expect(AppSettings.parseServerURL("") == nil)
    }
}
