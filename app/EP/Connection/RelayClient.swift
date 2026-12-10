import EPAPI
import Foundation
import Network
import Observation
import Synchronization

/// Lends this Mac's internet connection to the server for Bandcamp and YouTube: the
/// server's relay (`server/ep/relay.py`, `EP_RELAY`). Its import jobs are "Waiting for
/// Proxy" until a client like this one is connected.
///
/// While the server is reachable and its relay is on (`GET /api/relay`), the app holds the
/// control WebSocket `/api/relay/control` open. For each `{"open": id, "host", "port"}` it
/// dials the host (ports 80 and 443, no private or local addresses) and opens
/// `/api/relay/streams/<id>`, then copies bytes both ways until either side closes; a host it
/// cannot reach is answered with `{"failed": id, "error"}`. The bytes are TLS between the
/// server's programs and the site: the app sees host names only.
///
/// Nothing waits for ever: dialling times out after 15 s, a server that stops answering
/// pings (every 20 s) is dropped after 45 s, and when the control socket ends every stream
/// ends with it. The app then tries again after 5, 10, 20, then every 30 seconds; with the
/// relay off it asks again every minute.
@Observable
final class RelayClient {
    enum State: Equatable {
        /// The server does not use a relay (or is not reachable).
        case off
        case connecting
        case connected
        /// The control socket ended; trying again soon.
        case reconnecting(message: String)
    }

    private(set) var state: State = .off
    /// Connections relayed since the app started.
    private(set) var relayed = 0

    @ObservationIgnored private let connection: ServerConnection
    @ObservationIgnored private let session: URLSession
    @ObservationIgnored private var task: Task<Void, Never>?
    /// The open streams, by the server's stream id: cancelled when the control socket ends.
    @ObservationIgnored private var streams: [String: Task<Void, Never>] = [:]

    nonisolated static let allowedPorts: Set<Int> = [80, 443]
    static let retryDelays: [Duration] = [.seconds(5), .seconds(10), .seconds(20), .seconds(30)]
    static let pingInterval: Duration = .seconds(20)
    static let pongTimeout: TimeInterval = 45

    init(connection: ServerConnection, session: URLSession = .shared) {
        self.connection = connection
        self.session = session
    }

    func start() {
        guard task == nil else { return }
        task = Task { [weak self] in await self?.run() }
    }

    func stop() {
        task?.cancel()
        task = nil
    }

    private func run() async {
        var failures = 0
        while !Task.isCancelled {
            guard connection.isConnected else {
                state = .off
                try? await Task.sleep(for: .seconds(5))
                continue
            }
            let base = connection.serverURL
            guard let relay = try? await connection.client.getRelay().ok.body.json, relay.enabled else {
                state = .off
                failures = 0
                try? await Task.sleep(for: .seconds(60))
                continue
            }
            state = .connecting
            let message = await serve(base: base)
            guard !Task.isCancelled else { break }
            failures += 1
            state = .reconnecting(message: message)
            let delay = Self.retryDelays[min(failures, Self.retryDelays.count) - 1]
            try? await Task.sleep(for: delay)
        }
        state = .off
    }

    /// One control session, until it ends: why it ended.
    private func serve(base: URL) async -> String {
        guard let url = Self.webSocketURL(base, path: "/api/relay/control", name: Self.clientName) else {
            return String(localized: "Not a server address: \(base.hostAndPort)")
        }
        let control = session.webSocketTask(with: Self.webSocketRequest(url))
        control.resume()
        let lastPong = Mutex(Date.now)
        let pinger = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: Self.pingInterval)
                guard !Task.isCancelled else { return }
                if Date.now.timeIntervalSince(lastPong.withLock { $0 }) > Self.pongTimeout
                    || self?.connection.serverURL != base
                {
                    control.cancel(with: .goingAway, reason: nil)
                    return
                }
                control.sendPing { error in
                    if error == nil { lastPong.withLock { $0 = .now } }
                }
            }
        }
        defer {
            pinger.cancel()
            control.cancel(with: .goingAway, reason: nil)
            for stream in streams.values { stream.cancel() }
            streams.removeAll()
        }
        do {
            while !Task.isCancelled {
                let message = try await control.receive()
                state = .connected
                lastPong.withLock { $0 = .now }
                guard case .string(let text) = message, let open = OpenRequest(json: text) else { continue }
                relay(open, base: base, control: control)
            }
            return ""
        } catch {
            return Self.describe(error)
        }
    }

    private func relay(_ open: OpenRequest, base: URL, control: URLSessionWebSocketTask) {
        guard let url = Self.webSocketURL(base, path: "/api/relay/streams/\(open.id)") else { return }
        relayed += 1
        let session = session
        streams[open.id] = Task { [weak self] in
            await RelayStream.run(open, streamURL: url, session: session, control: control)
            self?.streams[open.id] = nil
        }
    }

    // MARK: - Helpers

    nonisolated static var clientName: String {
        Host.current().localizedName ?? ProcessInfo.processInfo.hostName
    }

    /// `ws(s)://<server>/<path>`: the server address with the WebSocket scheme.
    nonisolated static func webSocketURL(_ base: URL, path: String, name: String? = nil) -> URL? {
        guard var components = URLComponents(url: base, resolvingAgainstBaseURL: true) else { return nil }
        switch components.scheme?.lowercased() {
        case "http": components.scheme = "ws"
        case "https": components.scheme = "wss"
        default: return nil
        }
        let prefix = components.path.hasSuffix("/") ? String(components.path.dropLast()) : components.path
        components.path = prefix + path
        components.queryItems = name.map { [URLQueryItem(name: "name", value: $0)] }
        return components.url
    }

    /// A request for a WebSocket URL. URLSession answers an HTTP request's 401 with the
    /// credentials in its URL (`http://user:password@host`, a server with
    /// `EP_AUTH_USERNAME`), but not a WebSocket handshake's, which the server refuses: it
    /// gets them as an `Authorization: Basic` header.
    nonisolated static func webSocketRequest(_ url: URL) -> URLRequest {
        var request = URLRequest(url: url)
        if let user = url.user(percentEncoded: false), let password = url.password(percentEncoded: false) {
            let credentials = Data("\(user):\(password)".utf8).base64EncodedString()
            request.setValue("Basic \(credentials)", forHTTPHeaderField: "Authorization")
        }
        return request
    }

    private static func describe(_ error: any Error) -> String {
        (error as? URLError)?.localizedDescription ?? error.localizedDescription
    }
}

/// `{"open": id, "host": ..., "port": ...}` from the server.
nonisolated struct OpenRequest: Decodable, Sendable, Equatable {
    let id: String
    let host: String
    let port: Int

    enum CodingKeys: String, CodingKey {
        case id = "open"
        case host, port
    }

    init?(json: String) {
        guard let value = try? JSONDecoder().decode(Self.self, from: Data(json.utf8)) else { return nil }
        self = value
    }

    init(id: String, host: String, port: Int) {
        (self.id, self.host, self.port) = (id, host, port)
    }
}

/// One relayed connection: the host, dialled from here, and the server's stream WebSocket.
nonisolated enum RelayStream {
    static let connectTimeout: Duration = .seconds(15)
    static let chunk = 64 * 1024

    static func run(
        _ open: OpenRequest, streamURL: URL, session: URLSession, control: URLSessionWebSocketTask
    ) async {
        let remote: NWConnection
        do {
            guard isAllowed(host: open.host, port: open.port) else {
                throw RelayError.notAllowed(open.host, open.port)
            }
            remote = try await connect(host: open.host, port: open.port)
        } catch {
            let reply = ["failed": open.id, "error": String(describing: error)]
            if let data = try? JSONEncoder().encode(reply), let text = String(data: data, encoding: .utf8) {
                try? await control.send(.string(text))
            }
            return
        }
        let stream = session.webSocketTask(with: RelayClient.webSocketRequest(streamURL))
        stream.resume()
        await withTaskCancellationHandler {
            await withTaskGroup(of: Void.self) { group in
                group.addTask {  // the host → the server
                    while let data = try? await receive(remote) {
                        guard (try? await stream.send(.data(data))) != nil else { return }
                    }
                }
                group.addTask {  // the server → the host
                    while let message = try? await stream.receive() {
                        if case .data(let data) = message {
                            guard (try? await send(data, to: remote)) != nil else { return }
                        }
                    }
                }
                // Either side ended: end both (pending calls on the other side fail).
                await group.next()
                remote.cancel()
                stream.cancel(with: .normalClosure, reason: nil)
                group.cancelAll()
            }
        } onCancel: {
            remote.cancel()
            stream.cancel(with: .goingAway, reason: nil)
        }
    }

    /// Web ports only, and never this Mac's own network: no loopback, private, link-local
    /// or carrier-grade NAT (tailnet) addresses, no `localhost` or `.local` names.
    static func isAllowed(host: String, port: Int) -> Bool {
        guard RelayClient.allowedPorts.contains(port) else { return false }
        let name = host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
        if name == "localhost" || name.hasSuffix(".localhost") || name.hasSuffix(".local") { return false }
        if let v4 = IPv4Address(host) {
            let b = [UInt8](v4.rawValue)
            return
                !(b[0] == 0 || b[0] == 10 || b[0] == 127 || (b[0] == 169 && b[1] == 254)
                || (b[0] == 172 && (16...31).contains(b[1])) || (b[0] == 192 && b[1] == 168)
                || (b[0] == 100 && (64...127).contains(b[1])) || b[0] >= 224)
        }
        if let v6 = IPv6Address(host) {
            let b = [UInt8](v6.rawValue)
            return
                !(v6.isLoopback || v6.isLinkLocal || v6 == .any || (b[0] & 0xFE) == 0xFC
                || v6.isMulticast || v6.isIPv4Mapped)
        }
        return true
    }

    /// The host, connected (or why not, within `connectTimeout`).
    static func connect(host: String, port: Int) async throws -> NWConnection {
        guard let raw = UInt16(exactly: port), let endpointPort = NWEndpoint.Port(rawValue: raw) else {
            throw RelayError.notAllowed(host, port)
        }
        let remote = NWConnection(host: NWEndpoint.Host(host), port: endpointPort, using: .tcp)
        let timeout = Task {
            try await Task.sleep(for: connectTimeout)
            remote.cancel()
        }
        defer { timeout.cancel() }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
                let once = Once(continuation)
                remote.stateUpdateHandler = { state in
                    switch state {
                    case .ready: once.resume(with: .success(()))
                    // No route, DNS failure: fail now rather than wait for the network.
                    case .waiting(let error), .failed(let error): once.resume(with: .failure(error))
                    case .cancelled: once.resume(with: .failure(RelayError.timedOut(host, port)))
                    default: break
                    }
                }
                remote.start(queue: .global(qos: .utility))
            }
        } onCancel: {
            remote.cancel()
        }
        remote.stateUpdateHandler = { state in
            if case .failed = state { remote.cancel() }
        }
        return remote
    }

    /// The next bytes from the host; nil when it closed.
    static func receive(_ remote: NWConnection) async throws -> Data? {
        try await withCheckedThrowingContinuation { continuation in
            remote.receive(minimumIncompleteLength: 1, maximumLength: chunk) { data, _, isComplete, error in
                if let data, !data.isEmpty {
                    continuation.resume(returning: data)
                } else if let error {
                    continuation.resume(throwing: error)
                } else if isComplete {
                    continuation.resume(returning: nil)
                } else {
                    continuation.resume(returning: Data())
                }
            }
        }
    }

    static func send(_ data: Data, to remote: NWConnection) async throws {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            remote.send(
                content: data,
                completion: .contentProcessed { error in
                    if let error { continuation.resume(throwing: error) } else { continuation.resume() }
                })
        }
    }
}

nonisolated enum RelayError: Error, CustomStringConvertible {
    case notAllowed(String, Int)
    case timedOut(String, Int)

    var description: String {
        switch self {
        case .notAllowed(let host, let port): "\(host):\(port) is not relayed"
        case .timedOut(let host, let port): "\(host):\(port) did not answer"
        }
    }
}

/// Resumes a continuation once (state updates keep coming after the first answer).
private nonisolated final class Once: Sendable {
    private let continuation: Mutex<CheckedContinuation<Void, any Error>?>

    init(_ continuation: CheckedContinuation<Void, any Error>) {
        self.continuation = Mutex(continuation)
    }

    func resume(with result: Result<Void, any Error>) {
        continuation.withLock { value in
            value?.resume(with: result)
            value = nil
        }
    }
}
