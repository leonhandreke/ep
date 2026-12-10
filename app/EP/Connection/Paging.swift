import EPAPI

/// Every item of a paged list endpoint: pages of `pageSize` (the API's largest) until
/// the length the server reports (`X-Total-Count`) is reached. `page` fetches one page
/// at `offset` and returns its items with that total.
nonisolated func allPages<Item>(
    pageSize: Int = 1000,
    _ page: (_ limit: Int, _ offset: Int) async throws -> (items: [Item], total: Int)
) async throws -> [Item] {
    var items: [Item] = []
    while true {
        let (batch, total) = try await page(pageSize, items.count)
        items += batch
        if batch.isEmpty || items.count >= total { return items }
    }
}

/// Every item of the paged lists the app loads whole, page by page (`allPages`).
extension Client {
    nonisolated func allRadioShows() async throws -> [Components.Schemas.RadioShowRead] {
        try await allPages { limit, offset in
            let ok = try await listRadioShows(query: .init(limit: limit, offset: offset)).ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    nonisolated func allRadioShowEpisodes(_ id: String) async throws -> [Components.Schemas.RadioEpisodeRead] {
        try await allPages { limit, offset in
            let ok = try await listRadioShowEpisodes(path: .init(id: id), query: .init(limit: limit, offset: offset)).ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    /// An artist's release groups, radio-only ones included (marked `radioOnly`).
    nonisolated func allArtistReleaseGroups(_ id: String) async throws
        -> [Components.Schemas.ArtistReleaseGroupRead]
    {
        try await allPages { limit, offset in
            let ok = try await listArtistReleaseGroups(
                path: .init(id: id), query: .init(includeRadioOnly: true, limit: limit, offset: offset)
            ).ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    /// The release groups an artist appears on, radio-only ones included (marked `radioOnly`).
    nonisolated func allArtistAppearances(_ id: String) async throws
        -> [Components.Schemas.ArtistReleaseGroupRead]
    {
        try await allPages { limit, offset in
            let ok = try await listArtistAppearances(
                path: .init(id: id), query: .init(includeRadioOnly: true, limit: limit, offset: offset)
            ).ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    /// An artist's recordings on no release group (`standalone`), radio-only ones included.
    nonisolated func allArtistLooseRecordings(_ id: String) async throws
        -> [Components.Schemas.PlayableRecordingRead]
    {
        try await allPages { limit, offset in
            let ok = try await listArtistRecordings(
                path: .init(id: id),
                query: .init(standalone: true, includeRadioOnly: true, limit: limit, offset: offset)
            ).ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    nonisolated func allReleaseGroupTracks(_ id: String) async throws -> [Components.Schemas.TrackRead] {
        try await allPages { limit, offset in
            let ok = try await listReleaseGroupTracks(path: .init(id: id), query: .init(limit: limit, offset: offset))
                .ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }
}

/// A release group with all its tracks.
struct LoadedAlbum {
    var group: Components.Schemas.ReleaseGroupDetail
    var tracks: [Components.Schemas.TrackRead]

    /// The tracks as rows, credited against the album's artist.
    var rows: [TrackRow] { tracks.map { TrackRow(track: $0, albumCreditID: group.artistCredit.id) } }
}

extension Client {
    /// A release group and all its tracks (`GET /api/release-groups/{id}` alongside its
    /// track pages).
    nonisolated func loadAlbum(_ id: String) async throws -> LoadedAlbum {
        async let detail = getReleaseGroup(path: .init(id: id)).ok.body.json
        let tracks = try await allReleaseGroupTracks(id)
        return LoadedAlbum(group: try await detail, tracks: tracks)
    }
}
