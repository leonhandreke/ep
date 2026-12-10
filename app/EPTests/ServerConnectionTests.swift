import EPAPI
import Foundation
import HTTPTypes
import Synchronization
import Testing

@testable import EP

@Suite(.timeLimit(.minutes(1)))
struct ServerConnectionTests {
    @Test func connectsWhenTheServerAnswers() async throws {
        let transport = StubTransport(json: Fixtures.server)
        let connection = ServerConnection(serverURL: URL(string: "http://ep.test:8000")!, transport: transport)

        await connection.connect()

        guard case .connected(let server) = connection.state else {
            Issue.record("expected connected, got \(connection.state)")
            return
        }
        #expect(server.version == "0.1.0")
        #expect(server.counts.artists == 12)
        #expect(transport.requests.first?.request.path == "/api/server")
    }

    @Test func isUnreachableWhenTheRequestFailsAndRecoversOnRetry() async throws {
        let up = Mutex(false)
        let transport = StubTransport { _ in
            guard up.withLock({ $0 }) else { throw URLError(.cannotConnectToHost) }
            return (
                HTTPResponse(status: .ok, headerFields: [.contentType: "application/json"]), Data(Fixtures.server.utf8)
            )
        }
        let connection = ServerConnection(serverURL: URL(string: "http://ep.test:8000")!, transport: transport)

        await connection.connect()
        #expect(!connection.isConnected)
        guard case .unreachable = connection.state else {
            Issue.record("expected unreachable, got \(connection.state)")
            return
        }

        up.withLock { $0 = true }
        await connection.connect()
        #expect(connection.isConnected)
    }

    @Test func anUnexpectedStatusIsUnreachable() async {
        let transport = StubTransport(status: .internalServerError, json: #"{"detail": "boom"}"#)
        let connection = ServerConnection(serverURL: URL(string: "http://ep.test:8000")!, transport: transport)
        await connection.connect()
        #expect(!connection.isConnected)
    }

    @Test func retriesWaitLongerUpToTheLastDelay() {
        let delays: [Duration] = [.seconds(5), .seconds(10), .seconds(30)]
        let waits = (0...5).map { ServerConnection.retryDelay(afterFailures: $0, delays: delays) }
        #expect(waits == [nil, .seconds(5), .seconds(10), .seconds(30), .seconds(30), .seconds(30)])
        #expect(ServerConnection.retryDelay(afterFailures: 1, delays: []) == nil)
    }

    @Test func anUnreachableServerIsTriedAgainUntilItAnswers() async throws {
        let up = Mutex(false)
        let transport = StubTransport { _ in
            guard up.withLock({ $0 }) else { throw URLError(.cannotConnectToHost) }
            return (
                HTTPResponse(status: .ok, headerFields: [.contentType: "application/json"]), Data(Fixtures.server.utf8)
            )
        }
        let connection = ServerConnection(
            serverURL: URL(string: "http://ep.test")!, transport: transport, retryDelays: [.milliseconds(50)])

        await connection.connect()
        #expect(connection.isOffline && connection.retryAt != nil)
        up.withLock { $0 = true }
        for _ in 0..<100 where !connection.isConnected { try await Task.sleep(for: .milliseconds(20)) }
        #expect(connection.isConnected && !connection.isOffline && connection.retryAt == nil)
        #expect(transport.requests.count >= 2)
    }
}
