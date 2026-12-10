import EPAPI
import Foundation
import HTTPTypes
import Testing

@testable import EP

/// JSON for the radio reads.
nonisolated enum RadioFixtures {
    static let stamp = LibraryFixtures.stamp

    static func show(_ id: String, _ name: String) -> String {
        #"{"id": "\#(id)", \#(stamp), "station": "nts", "slug": "s", "name": "\#(name)", "description": "", "image_url": null, "link": "[[radio_show:\#(id)|\#(name)]]"}"#
    }

    static func showDetail(_ id: String, _ name: String, episodes: Int) -> String {
        #"{"id": "\#(id)", \#(stamp), "station": "nts", "slug": "s", "name": "\#(name)", "description": "", "episode_count": \#(episodes), "image_url": null, "link": "l"}"#
    }

    static func episode(_ id: String, _ name: String, show: String) -> String {
        #"{"id": "\#(id)", \#(stamp), "show_id": "\#(show)", "slug": "e", "name": "\#(name)", "description": "", "broadcast_at": "2025-03-14T22:00:00.000Z", "location": "London", "url": "https://x", "source_id": "f1", "image_url": null, "link": "l"}"#
    }

    static let playback =
        #"{"source_id": "f1", "file_source_id": "f1", "start_ms": 0, "end_ms": null, "file_duration_ms": 60000, "media_type": "audio/ogg", "codec": "opus", "stream_url": "/api/sources/f1/stream"}"#

    static func episodeTrack(
        _ id: String, position: Int, start: Int?, recording: String? = nil, state: String = "not_matched",
        estimated: Bool = false
    ) -> String {
        let recordingJSON =
            recording.map {
                LibraryFixtures.recording($0, "Jóga", credit: LibraryFixtures.credit("c1", "Björk", artists: ["a1"]))
            } ?? "null"
        let startJSON = start.map(String.init) ?? "null"
        return
            #"{"id": "\#(id)", \#(stamp), "episode_id": "e1", "position": \#(position), "artist_text": "Björk", "title_text": "Jóga", "start_ms": \#(startJSON), "end_ms": null, "offset_is_estimate": \#(estimated), "source_id": null, "recording": \#(recordingJSON), "in_library": \#(state == "in_library"), "library_playback": null, "playback": null, "state": "\#(state)", "musicbrainz_lookup": null, "musicbrainz_lookup_detail": "", "added_by_hand": false}"#
    }

    static func episodeDetail(_ id: String, show: String, tracks: [String]) -> String {
        let base = episode(id, "Homage to the night shift", show: show).dropLast()
        return
            #"\#(base), "show": \#(Self.show(show, "Late Night Tapes")), "playback": \#(playback), "duration_ms": 60000, "tracks": [\#(tracks.joined(separator: ","))]}"#
    }

    static var routes: [String: (HTTPResponse.Status, String)] {
        [
            "/api/server": (.ok, Fixtures.server),
            "/api/radio/shows": (.ok, "[\(show("s1", "Late Night Tapes"))]"),
            "/api/radio/shows/s1": (.ok, showDetail("s1", "Late Night Tapes", episodes: 1)),
            "/api/radio/shows/s1/episodes": (.ok, "[\(episode("e1", "Homage to the night shift", show: "s1"))]"),
            "/api/radio/episodes/e1": (
                .ok,
                episodeDetail(
                    "e1", show: "s1",
                    tracks: [
                        episodeTrack("t1", position: 1, start: 5000, recording: "r1", state: "in_library"),
                        episodeTrack("t2", position: 2, start: 15000, estimated: true),
                    ])
            ),
        ]
    }
}

private typealias R = RadioFixtures

@Suite(.timeLimit(.minutes(1)))
struct RadioBrowserTests {
    @Test func selectingAShowAndEpisodeLoadsTheTracklistAndHistoryGoesBack() async throws {
        let radio = RadioBrowser(connection: await stubConnection(StubServer(R.routes)))
        radio.reload()
        await radio.settle()
        #expect(radio.shows.map(\.name) == ["Late Night Tapes"])

        radio.select(show: "s1")
        await radio.settle()
        #expect(radio.show?.episodeCount == 1)
        #expect(radio.episodes.map(\.id) == ["e1"])

        radio.select(episode: "e1")
        await radio.settle()
        try #require(radio.tracks.count == 2)
        #expect(radio.tracks.map(\.id) == ["t1", "t2"])
        #expect(RadioFormat.tracklistMeta(try #require(radio.episode)) == "2 tracks · 1:00 · 1 matched")
        #expect(RadioFormat.time(radio.tracks[1]) == "~0:15")
        #expect(RadioFormat.state(radio.tracks[1]) == "not matched")
        #expect(RadioFormat.help(radio.tracks[1]) == "Not matched\nTime estimated.")
        #expect(RadioFormat.state(radio.tracks[0]) == "in library, no file")

        // Selecting an episode track is not a navigation; Back goes to the show.
        radio.select(track: "t2")
        radio.goBack()
        #expect(radio.location == RadioLocation(showID: "s1"))
        #expect(radio.episode == nil)
        radio.goForward()
        await radio.settle()
        #expect(radio.location == RadioLocation(showID: "s1", episodeID: "e1", trackID: "t2"))
        #expect(radio.tracks.count == 2)
    }

    @Test func navigateToAnEpisodeTrackAsksTheEpisodeForItsShow() async throws {
        let radio = RadioBrowser(connection: await stubConnection(StubServer(R.routes)))
        radio.navigate(to: OpenTarget(entity: EntityRef(type: .radioEpisode, id: "e1"), episodeTrackID: "t2"))
        await radio.settle()
        #expect(radio.location == RadioLocation(showID: "s1", episodeID: "e1", trackID: "t2"))
        #expect(radio.selectedTrack?.position == 2)
        #expect(radio.episodes.count == 1)
        #expect(radio.canGoBack)

        // A Library entity is not the Radio view's business.
        #expect(try await radio.resolve(OpenTarget(entity: EntityRef(type: .artist, id: "a1"))) == nil)
    }

    @Test func playingFromAnEpisodeTrackHandsTheEpisodeToThePlayer() async throws {
        let radio = RadioBrowser(connection: await stubConnection(StubServer(R.routes)))
        var played: (String, String?)?
        radio.onPlay = { episode, trackID in played = (episode.id, trackID) }
        radio.navigate(to: OpenTarget(entity: EntityRef(type: .radioEpisode, id: "e1")))
        await radio.settle()
        radio.play(from: "t2")
        #expect(played?.0 == "e1" && played?.1 == "t2")
    }

    @Test func repointingSendsTheRecordingAndUnmatchingSendsAnExplicitNull() async throws {
        var routes = R.routes
        routes["PATCH /api/radio/episode-tracks/t2"] = (.ok, R.episodeTrack("t2", position: 2, start: 15000))
        let server = StubServer(routes)
        let radio = RadioBrowser(connection: await stubConnection(server))
        radio.navigate(to: OpenTarget(entity: EntityRef(type: .radioEpisode, id: "e1")))
        await radio.settle()
        let loads = server.requests.filter { $0.target == "/api/radio/episodes/e1" }.count

        radio.repoint(track: "t2", to: "r9")
        await radio.settle()
        radio.repoint(track: "t2", to: nil)
        await radio.settle()

        let patches = server.requests.filter { $0.method == .patch }
        let bodies = try patches.map { try JSONSerialization.jsonObject(with: #require($0.body)) as? NSDictionary }
        #expect(bodies == [["recording_id": "r9"], ["recording_id": NSNull()]])
        // The tracklist is read again after each change.
        #expect(server.requests.filter { $0.target == "/api/radio/episodes/e1" }.count == loads + 2)
        #expect(radio.trackError == nil)
    }

    @Test func aFailedRepointIsShown() async throws {
        let radio = RadioBrowser(connection: await stubConnection(StubServer(R.routes)))
        radio.navigate(to: OpenTarget(entity: EntityRef(type: .radioEpisode, id: "e1")))
        await radio.settle()
        radio.repoint(track: "t2", to: "r9")
        await radio.settle()
        #expect(radio.trackError != nil)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1)))
struct RadioPlayingTests {
    /// An episode played from the Radio view is shown there at the entry playing; a
    /// track's radio excerpt played from the Library is shown in the Library.
    @Test func showPlayingGoesToTheEpisodeAtTheEntryPlaying() async throws {
        let connection = ServerConnection(serverURL: URL(string: "http://ep.test")!, transport: StubServer())
        let player = Player(connection: connection, engine: StubEngine(), tickInterval: .seconds(3600))
        let client = Client.ep(
            serverURL: URL(string: "http://ep.test")!, transport: StubTransport(json: PlayerFixtures.episode))
        let episode = try await client.getRadioEpisode(path: .init(id: "ep1")).ok.body.json

        player.playEpisode(episode, from: "e2")
        #expect(
            player.radioTarget == OpenTarget(entity: EntityRef(type: .radioEpisode, id: "ep1"), episodeTrackID: "e2"))
        #expect(player.canShowPlaying)
    }
}
