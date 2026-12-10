import Foundation
import Testing

@testable import EP

struct RelayClientTests {
    @Test func webSocketURLsFollowTheServerAddress() {
        let local = URL(string: "http://localhost:8000")!
        #expect(
            RelayClient.webSocketURL(local, path: "/api/relay/control", name: "Mac (2)")?.absoluteString
                == "ws://localhost:8000/api/relay/control?name=Mac%20(2)")
        let tailnet = URL(string: "https://ep.example.ts.net/")!
        #expect(
            RelayClient.webSocketURL(tailnet, path: "/api/relay/streams/abc")?.absoluteString
                == "wss://ep.example.ts.net/api/relay/streams/abc")
        #expect(RelayClient.webSocketURL(URL(string: "ftp://x")!, path: "/api/relay/control") == nil)
    }

    @Test func credentialsInTheServerAddressAreSentToWebSockets() throws {
        let base = try #require(AppSettings.parseServerURL("leon:p%40ss@localhost:8000"))
        #expect(base.hostAndPort == "localhost:8000")
        let url = try #require(RelayClient.webSocketURL(base, path: "/api/relay/control"))
        #expect(url.absoluteString == "ws://leon:p%40ss@localhost:8000/api/relay/control")
        #expect(
            RelayClient.webSocketRequest(url).value(forHTTPHeaderField: "Authorization")
                == "Basic " + Data("leon:p@ss".utf8).base64EncodedString())
        let open = try #require(
            RelayClient.webSocketURL(URL(string: "http://localhost:8000")!, path: "/api/relay/control"))
        #expect(RelayClient.webSocketRequest(open).value(forHTTPHeaderField: "Authorization") == nil)
    }

    @Test func onlyWebPortsOfPublicHostsAreDialled() {
        #expect(RelayStream.isAllowed(host: "www.youtube.com", port: 443))
        #expect(RelayStream.isAllowed(host: "fourtet.bandcamp.com", port: 80))
        #expect(RelayStream.isAllowed(host: "142.250.185.78", port: 443))
        #expect(RelayStream.isAllowed(host: "2a00:1450:4001:82b::200e", port: 443))
        #expect(!RelayStream.isAllowed(host: "www.youtube.com", port: 22))
        for host in [
            "localhost", "printer.local", "127.0.0.1", "10.0.0.1", "172.20.1.1", "192.168.1.1",
            "169.254.1.1", "100.100.100.100", "0.0.0.0", "::1", "fe80::1", "fd7a:115c:a1e0::1",
        ] {
            #expect(!RelayStream.isAllowed(host: host, port: 443), "\(host)")
        }
    }

    @Test func openRequestsAreDecoded() {
        #expect(
            OpenRequest(json: #"{"open": "a1", "host": "www.youtube.com", "port": 443}"#)
                == OpenRequest(id: "a1", host: "www.youtube.com", port: 443))
        #expect(OpenRequest(json: #"{"hello": 1}"#) == nil)
    }
}
