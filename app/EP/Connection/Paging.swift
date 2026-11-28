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

    nonisolated func allArtistReleaseGroups(_ id: String) async throws -> [Components.Schemas.ReleaseGroupRead] {
        try await allPages { limit, offset in
            let ok = try await listArtistReleaseGroups(path: .init(id: id), query: .init(limit: limit, offset: offset))
                .ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    nonisolated func allArtistAppearances(_ id: String) async throws -> [Components.Schemas.ReleaseGroupRead] {
        try await allPages { limit, offset in
            let ok = try await listArtistAppearances(path: .init(id: id), query: .init(limit: limit, offset: offset)).ok
            return (try ok.body.json, ok.headers.xTotalCount)
        }
    }

    /// An artist's recordings on no release group (`standalone`).
    nonisolated func allArtistLooseRecordings(_ id: String) async throws
        -> [Components.Schemas.PlayableRecordingRead]
    {
        try await allPages { limit, offset in
            let ok = try await listArtistRecordings(
                path: .init(id: id), query: .init(standalone: true, limit: limit, offset: offset)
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
