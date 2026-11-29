import EPAPI
import SwiftUI

/// The body of a detail panel (§3.7): Note, Tags (a track: Playlists; an artist or album:
/// Links), Linked from and, for a track, Sources at the bottom, stacked 22 pt apart, scrolling together. `id`
/// prefixes the identifiers (`detail.artist`, …). The Radio view (stage 7) hosts Note,
/// Tags and Linked from in tabs.
struct DetailPanelBody: View {
    let details: EntityDetails
    let id: String
    let kind: DetailKind

    @Environment(ServerConnection.self) private var connection
    /// The artist's or album's links: the LINKS section is added only when it has
    /// something to show.
    @State private var links: ServiceLinks?

    var body: some View {
        switch details.phase {
        case .idle:
            Color.clear
        case .loading where details.entity == nil:
            NoteSkeleton()
        case .failed(let message) where details.entity == nil:
            ColumnMessage(id: id, text: message) { details.reload() }
        default:
            ScrollView {
                VStack(alignment: .leading, spacing: Metrics.sectionSpacing) {
                    NoteSection(details: details, id: id)
                    TagsSection(details: details, id: id)
                    if case .track = kind, let ref = details.ref, ref.type == .recording {
                        PlaylistsSection(recordingID: ref.id, id: id)
                    }
                    if let links, links.isShown, links.ref == details.ref {
                        LinksSection(links: links, id: id)
                    }
                    LinkedFromSection(details: details, id: id, kind: kind)
                    if case .track = kind, let ref = details.ref, ref.type == .recording {
                        SourcesSection(recordingID: ref.id, id: id)
                    }
                }
                .padding(.top, 14)
                .padding(.horizontal, 18)
                .padding(.bottom, 24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .task(id: details.ref) {
                let links = links ?? ServiceLinks(connection: connection)
                self.links = links
                links.show(details.ref)
            }
        }
    }
}

/// Which panel the sections are in: the headings differ (§3.7).
enum DetailKind {
    case artist(name: String?), album, track, show, episode

    func radioHeading(_ count: Int) -> String {
        switch self {
        case .artist(let name?): String(localized: "Radio episodes that played \(name) · \(count)")
        case .album: String(localized: "Radio episodes that played this album · \(count)")
        default: String(localized: "Radio episodes that played this · \(count)")
        }
    }
}

/// A section: 11 pt uppercase label over a hairline, with an optional trailing accessory.
struct DetailSection<Accessory: View, Content: View>: View {
    let title: String
    let id: String
    @ViewBuilder var accessory: Accessory
    @ViewBuilder var content: Content

    /// In a tab, the tab names the section: its label is left out.
    @Environment(\.detailSectionTitles) private var showsTitle

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if showsTitle {
                HStack(alignment: .firstTextBaseline) {
                    Text(title).sectionLabelStyle().accessibilityAddTraits(.isHeader)
                    Spacer(minLength: 8)
                    accessory
                }
                .padding(.bottom, 6)
                .overlay(alignment: .bottom) { HairlineDivider() }
            } else {
                HStack {
                    Spacer(minLength: 0)
                    accessory
                }
            }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(id)
    }
}

extension EnvironmentValues {
    /// Whether detail sections show their label (false inside the Radio view's tabs).
    @Entry var detailSectionTitles = true
}

extension DetailSection where Accessory == EmptyView {
    init(title: String, id: String, @ViewBuilder content: () -> Content) {
        self.init(title: title, id: id, accessory: { EmptyView() }, content: content)
    }
}

/// The note skeleton (§11.3): a 12 pt bar at 40 % and 9 pt bars at 92 % and 78 %, shown
/// only after 300 ms.
private struct NoteSkeleton: View {
    @State private var visible = false

    var body: some View {
        GeometryReader { geometry in
            VStack(alignment: .leading, spacing: 10) {
                if visible {
                    bar(width: geometry.size.width * 0.4, height: 12)
                    bar(width: geometry.size.width * 0.92, height: 9)
                    bar(width: geometry.size.width * 0.78, height: 9)
                }
            }
        }
        .padding(.top, 18)
        .padding(.horizontal, 18)
        .task {
            try? await Task.sleep(for: Metrics.skeletonDelay)
            visible = true
        }
        .accessibilityElement()
        .accessibilityLabel("Loading")
        .accessibilityIdentifier("skeleton")
    }

    private func bar(width: CGFloat, height: CGFloat) -> some View {
        RoundedRectangle(cornerRadius: 3).fill(Palette.skel).frame(width: width, height: height)
    }
}
