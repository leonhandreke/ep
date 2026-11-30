import Testing

@testable import EP

/// `ep://<repository>/<path>` URIs shown as the repository and the decoded path.
struct RepositoryURITests {
    @Test func aFileIsItsRepositoryAndItsDecodedPath() throws {
        // The server's canonical form: quote(path, safe="/").
        let uri = try #require(
            RepositoryURI("ep://music/Bj%C3%B6rk/Homogenic%20%28Live%29/02%20J%C3%B3ga%20%23%3F%25.flac"))
        #expect(uri.repository == "music")
        #expect(uri.path == "Björk/Homogenic (Live)/02 Jóga #?%.flac")
        #expect(uri.displayText == "music › Björk/Homogenic (Live)/02 Jóga #?%.flac")
        #expect(uri.lastComponent == "02 Jóga #?%.flac")
        #expect(uri.parent.displayText == "music › Björk/Homogenic (Live)")
    }

    @Test func theRepositoryItselfAndAFileAtItsTop() throws {
        let root = try #require(RepositoryURI("ep://rips/"))
        #expect(root.path.isEmpty && root.displayText == "rips" && root.lastComponent == "rips")
        #expect(RepositoryURI("ep://rips")?.displayText == "rips")
        let top = try #require(RepositoryURI("ep://rips/a.flac"))
        #expect(top.parent.displayText == "rips")
    }

    @Test func anythingElseIsShownAsItIs() {
        #expect(RepositoryURI("https://bjork.bandcamp.com/track/joga") == nil)
        #expect(RepositoryURI("/library/a.flac") == nil)
        #expect(RepositoryURI("ep://") == nil && RepositoryURI("ep:///a.flac") == nil)
        #expect(RepositoryURI.display("https://youtube.com/watch?v=x") == "https://youtube.com/watch?v=x")
        // A malformed escape is kept rather than dropped.
        #expect(RepositoryURI.display("ep://music/100%.flac") == "music › 100%.flac")
    }
}
