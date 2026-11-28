import EPAPI
import Observation
import SwiftUI

// The service logos (Assets.xcassets: ServiceWikipedia, ServiceBandcamp, ServiceSpotify,
// ServiceMusicbrainz) are Simple Icons 13.21.0 (https://simpleicons.org,
// https://cdn.jsdelivr.net/npm/simple-icons@13.21.0/icons/<name>.svg), CC0 1.0; the
// brands themselves are their owners' trademarks. Template images: drawn in the link's
// colour.

/// LINKS in the artist and album panels: the entity's pages elsewhere (Wikipedia,
/// Bandcamp, Spotify, MusicBrainz), in the server's order, each its logo and name; a
/// click opens the page in the browser. "Loading links…" while a load takes long;
/// "Couldn't reach MusicBrainz" with Retry on a 502. Added only when `links.isShown`.
struct LinksSection: View {
    let links: ServiceLinks
    let id: String

    var body: some View {
        DetailSection(title: String(localized: "Links"), id: "\(id).links") {
            switch links.phase {
            case .loaded(let items):
                FlowLayout(spacing: 14) {
                    ForEach(Array(items.enumerated()), id: \.offset) { index, link in
                        LinkItem(link: link, id: "\(id).link.\(index)")
                    }
                }
            case .loading, .idle:
                TextRow(spacing: 6) {
                    ProgressView().controlSize(.mini).centeredOnText(size: 12)
                    Text("Loading links…").font(Typography.secondary).foregroundStyle(Palette.text3)
                }
            case .unreachable, .failed:
                TextRow(spacing: 8) {
                    Text(
                        links.phase == .unreachable
                            ? String(localized: "Couldn’t reach MusicBrainz.")
                            : String(localized: "Couldn’t load the links.")
                    )
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
                    Button("Retry") { links.retry() }
                        .buttonStyle(.link)
                        .font(Typography.secondary)
                        .accessibilityIdentifier("\(id).links.retry")
                }
            }
        }
    }
}

/// One link: the service's logo and name in `--accent`; the URL as tooltip.
private struct LinkItem: View {
    let link: Components.Schemas.ServiceLinkRead
    let id: String

    @Environment(\.openURL) private var openURL

    /// The logos at about the size of the 13 pt text.
    private static let logoSize: CGFloat = 12

    var body: some View {
        Button {
            if let url = URL(string: link.url) { openURL(url) }
        } label: {
            TextRow(spacing: 5) {
                Image(link.service.logo)
                    .renderingMode(.template)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .frame(width: Self.logoSize, height: Self.logoSize)
                    .centeredOnText()
                    .accessibilityHidden(true)
                Text(link.title).font(Typography.body)
            }
            .foregroundStyle(Palette.accent)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .pointerStyle(.link)
        .help(link.url)
        .accessibilityLabel(link.title)
        .accessibilityHint("Opens \(link.url) in the browser")
        .accessibilityIdentifier(id)
    }
}

extension Components.Schemas.ServiceLinkRead {
    /// "Wikipedia", "Wikipedia (de)" for another language than English, "Bandcamp".
    var title: String {
        let name = service.displayName
        guard service == .wikipedia, let label, !label.isEmpty, label.lowercased() != "en" else { return name }
        return "\(name) (\(label))"
    }
}

extension Components.Schemas.LinkService {
    var displayName: String {
        switch self {
        case .wikipedia: "Wikipedia"
        case .bandcamp: "Bandcamp"
        case .spotify: "Spotify"
        case .musicbrainz: "MusicBrainz"
        }
    }

    /// The service's logo (Simple Icons; a template image in the asset catalog).
    var logo: ImageResource {
        switch self {
        case .wikipedia: .serviceWikipedia
        case .bandcamp: .serviceBandcamp
        case .spotify: .serviceSpotify
        case .musicbrainz: .serviceMusicbrainz
        }
    }
}
