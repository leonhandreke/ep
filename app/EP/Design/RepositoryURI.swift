import Foundation

/// A file or folder in one of the server's repositories, named by its `ep://` URI
/// (`ep://<repository>/<path>`, the path percent-encoded with `/` left as it is: the
/// server's canonical form). The app never sees a path on the server or on this Mac: it
/// shows the repository and the decoded path ("music › Artist/Album/01.flac").
struct RepositoryURI: Equatable {
    /// The repository's name ("music").
    let repository: String
    /// The path inside it, decoded ("Artist/Album/01.flac"); empty for the repository itself.
    let path: String

    /// Nil for anything that is not an `ep://` URI with a repository name.
    init?(_ uri: String) {
        let prefix = "ep://"
        guard uri.count > prefix.count, uri.lowercased().hasPrefix(prefix) else { return nil }
        let rest = uri.dropFirst(prefix.count)
        let name = rest.prefix { $0 != "/" }
        guard !name.isEmpty else { return nil }
        let encoded = String(rest.dropFirst(name.count).drop { $0 == "/" })
        repository = String(name)
        path = encoded.removingPercentEncoding ?? encoded
    }

    /// The last part of the path ("01.flac"), else the repository's name.
    var lastComponent: String {
        path.split(separator: "/").last.map(String.init) ?? repository
    }

    /// The folder it is in ("music › Artist/Album" for a file in it; "music" for a file at the
    /// top, and for the repository itself).
    var parent: RepositoryURI {
        let parts = path.split(separator: "/")
        return RepositoryURI(repository: repository, path: parts.dropLast().joined(separator: "/"))
    }

    /// "music › Artist/Album/01.flac"; "music" for the repository itself.
    var displayText: String {
        path.isEmpty ? repository : "\(repository) › \(path)"
    }

    private init(repository: String, path: String) {
        self.repository = repository
        self.path = path
    }

    /// How a location is shown: an `ep://` URI as `displayText`, anything else (a link) as
    /// it is.
    static func display(_ uri: String) -> String {
        RepositoryURI(uri)?.displayText ?? uri
    }
}
