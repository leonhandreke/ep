import EPAPI
import SwiftUI

/// The Radio view's detail panels (§6, decision 1), on the lists' column grid: the
/// selected episode, or the show when no episode is selected, under the shows and
/// episodes ("Late Night Tapes · 14 Mar 2025 · London"); the selected tracklist entry's
/// recording under the tracklist, as the Library's track panel shows it. Each stacks its
/// sections like the Library's panels (`DetailPanelBody`).
struct RadioDetailPanels: View {
    let details: DetailPanelsModel
    @Binding var collapsed: Bool

    @Environment(RadioBrowser.self) private var radio

    var body: some View {
        ColumnGrid(spec: .radio, spans: [2, 1]) {
            DetailPanel(id: id, badge: badge, title: title, meta: meta, collapsed: $collapsed) {
                DetailPanelBody(details: details.radio, id: "detail.\(id)", kind: isEpisode ? .episode : .show)
            }
            DetailPanel(
                id: "radioTrack", badge: "Track", title: trackTitle, collapsed: $collapsed, trailingBorder: false
            ) {
                if let track = radio.selectedTrack, track.recording == nil {
                    UnmatchedTrackHint()
                } else {
                    DetailPanelBody(details: details.radioTrack, id: "detail.radioTrack", kind: .track)
                }
            }
        }
    }

    private var isEpisode: Bool { radio.location.episodeID != nil }
    private var badge: LocalizedStringKey { isEpisode ? "Episode" : "Show" }
    private var id: String { isEpisode ? "episode" : "show" }

    private var title: String? {
        if let episodeID = radio.location.episodeID {
            return radio.episode.flatMap { $0.id == episodeID ? $0.name : nil }
                ?? radio.episodes.first { $0.id == episodeID }?.name
        }
        guard let showID = radio.location.showID else { return nil }
        return radio.shows.first { $0.id == showID }?.name
    }

    private var meta: String? {
        if let episodeID = radio.location.episodeID {
            guard let episode = radio.episodes.first(where: { $0.id == episodeID }) else { return nil }
            return [radio.show?.name, Format.day(episode.broadcastAt), episode.location]
                .compactMap { $0?.isEmpty == false ? $0 : nil }.joined(separator: " · ")
        }
        guard let show = radio.show, show.id == radio.location.showID else { return nil }
        return String(localized: "\(show.station.displayName) · \(Format.count(show.episodeCount)) episodes")
    }

    /// The recording's title, or the station's text for an unmatched entry.
    private var trackTitle: String? {
        guard let track = radio.selectedTrack else { return nil }
        return track.recording?.title ?? track.titleText
    }
}

/// The track panel for a tracklist entry without a recording: nothing to note or tag yet.
private struct UnmatchedTrackHint: View {
    var body: some View {
        Text("This entry is matched to no recording. Choose one with “Match to Recording…” in its context menu.")
            .font(Typography.secondary)
            .foregroundStyle(Palette.text3)
            .padding(.horizontal, 18)
            .padding(.top, 14)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .accessibilityIdentifier("detail.radioTrack.unmatched")
    }
}
