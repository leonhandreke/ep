import EPAPI
import Foundation
import HTTPTypes
import OpenAPIRuntime

@testable import EP

/// A stand-in for the EP server: routes by method and path to JSON answers, and records
/// every request. A route is `"METHOD /path"`, or `"/path"` for GET; a path segment
/// `:name` matches any one segment (its value in `Request.params`). The most literal
/// route wins, and of equally literal ones the last added. Unrouted requests get the
/// `fallback` (404). A JSON array answer carries its length as `X-Total-Count`, as the
/// server's lists do, unless the response says otherwise.
nonisolated final class StubServer: ClientTransport, @unchecked Sendable {
    struct Request: Sendable {
        var method: HTTPRequest.Method
        /// The path with its query, as sent.
        var target: String
        /// The path without the query.
        var path: String
        var query: [URLQueryItem]
        var body: Data?
        /// The values of the matched route's `:name` segments.
        var params: [String: String] = [:]

        /// The first value of a query parameter.
        func query(_ name: String) -> String? { query.first { $0.name == name }?.value }

        /// The body as a JSON object (nil if it is none).
        var json: NSDictionary? { body.flatMap { try? JSONSerialization.jsonObject(with: $0) as? NSDictionary } }
    }

    struct Response: Sendable {
        var status: HTTPResponse.Status
        /// The body; nil sends none.
        var json: String?
        /// `X-Total-Count`; nil: the length of a JSON array body.
        var total: Int?

        static func json(_ json: String, status: HTTPResponse.Status = .ok, total: Int? = nil) -> Response {
            Response(status: status, json: json, total: total)
        }

        static let notFound = Response(status: .notFound, json: "{}")
    }

    typealias Handler = @Sendable (Request) throws -> Response

    /// Answers in turn, the last one again and again.
    final class Replies: @unchecked Sendable {
        private let lock = NSLock()
        private var answers: [Response]

        init(_ answers: [Response]) { self.answers = answers }

        func next() -> Response? {
            lock.withLock {
                guard let first = answers.first else { return nil }
                if answers.count > 1 { answers.removeFirst() }
                return first
            }
        }
    }

    private struct Route {
        var method: HTTPRequest.Method
        var segments: [Substring]
        var handler: Handler

        init(_ route: String, handler: @escaping Handler) {
            let parts = route.split(separator: " ", maxSplits: 1)
            method = parts.count == 2 ? HTTPRequest.Method(String(parts[0]))! : .get
            segments = (parts.last ?? "").split(separator: "/")
            self.handler = handler
        }

        var literals: Int { segments.count { !$0.hasPrefix(":") } }

        func match(_ method: HTTPRequest.Method, _ path: [Substring]) -> [String: String]? {
            guard method == self.method, path.count == segments.count else { return nil }
            var params: [String: String] = [:]
            for (segment, value) in zip(segments, path) {
                if segment.hasPrefix(":") {
                    params[String(segment.dropFirst())] = String(value)
                } else if segment != value {
                    return nil
                }
            }
            return params
        }
    }

    private let lock = NSLock()
    private var routes: [Route] = []
    private var recorded: [Request] = []
    /// What an unrouted request gets.
    var fallback: Handler {
        get { lock.withLock { _fallback } }
        set { lock.withLock { _fallback = newValue } }
    }
    private var _fallback: Handler = { _ in .notFound }

    /// Answers each route with 200 and its JSON.
    init(_ routes: [String: String] = [:]) {
        for (route, json) in routes { on(route, json: json) }
    }

    /// Answers each route with its status and JSON.
    init(_ routes: [String: (HTTPResponse.Status, String)]) {
        for (route, (status, json)) in routes { on(route, json: json, status: status) }
    }

    /// Answers a route by a handler, which sees the request (and may throw, as a
    /// transport error).
    @discardableResult func on(_ route: String, _ handler: @escaping Handler) -> Self {
        lock.withLock { routes.append(Route(route, handler: handler)) }
        return self
    }

    @discardableResult func on(_ route: String, json: String, status: HTTPResponse.Status = .ok) -> Self {
        on(route) { _ in .json(json, status: status) }
    }

    /// Answers a route in turn from `replies`, the last one repeating.
    @discardableResult func on(_ route: String, replies: [(HTTPResponse.Status, String)]) -> Self {
        let replies = Replies(replies.map { Response.json($1, status: $0) })
        return on(route) { _ in replies.next() ?? .notFound }
    }

    /// Everything asked so far, in order.
    var requests: [Request] { lock.withLock { recorded } }

    /// The requests a route matches (`"/path"`: GETs; `"* /path"`: any method).
    func requests(_ route: String) -> [Request] {
        let any = route.hasPrefix("* ")
        let pattern = Route(any ? "GET " + route.dropFirst(2) : route) { _ in .notFound }
        return requests.filter {
            pattern.match(any ? .get : $0.method, $0.path.split(separator: "/")) != nil
        }
    }

    func count(_ route: String) -> Int { requests(route).count }

    func send(
        _ request: HTTPRequest,
        body: HTTPBody?,
        baseURL: URL,
        operationID: String
    ) async throws -> (HTTPResponse, HTTPBody?) {
        let data: Data? = if let body { try await Data(collecting: body, upTo: 1 << 20) } else { nil }
        let target = request.path ?? ""
        let components = URLComponents(string: target)
        var stubRequest = Request(
            method: request.method, target: target, path: components?.path ?? target,
            query: components?.queryItems ?? [], body: data)
        let (handler, params) = lock.withLock { () -> (Handler, [String: String]) in
            recorded.append(stubRequest)
            let path = stubRequest.path.split(separator: "/")
            let matches = routes.enumerated().compactMap { index, route in
                route.match(request.method, path).map { (index, route, $0) }
            }
            guard let best = matches.max(by: { ($0.1.literals, $0.0) < ($1.1.literals, $1.0) }) else {
                return (_fallback, [:])
            }
            return (best.1.handler, best.2)
        }
        stubRequest.params = params
        let response = try handler(stubRequest)
        var fields: HTTPFields = [.contentType: "application/json"]
        let total =
            response.total
            ?? response.json.flatMap { (try? JSONSerialization.jsonObject(with: Data($0.utf8))) as? [Any] }?.count
        if let total { fields[HTTPField.Name("X-Total-Count")!] = String(total) }
        return (HTTPResponse(status: response.status, headerFields: fields), response.json.map { HTTPBody($0) })
    }
}

/// A connection to `transport`, connected (it has read `/server`, if the transport
/// answers it).
func stubConnection(_ transport: some ClientTransport) async -> ServerConnection {
    let connection = ServerConnection(serverURL: URL(string: "http://ep.test")!, transport: transport)
    await connection.connect()
    return connection
}
