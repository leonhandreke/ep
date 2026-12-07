import SwiftUI

struct NowPlayingInfo: View {
    let showPlaying: () -> Void
    @Environment(Player.self) private var player
    @State private var hovering = false

    var body: some View {
        let item = player.current
        let navigable = player.canShowPlaying
        HStack(spacing: 12) {
            // Square for an episode too: a circle cannot fill the corner.
            CoverThumbnail(path: item?.coverPath, size: Metrics.playerCover, radius: 0)
                .coverPreview(item?.coverPath, edge: .top)
            VStack(alignment: .leading, spacing: 1) {
                if let context = player.context {
                    Text(context)
                        .font(Typography.meta)
                        .monospacedDigit()
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                        .accessibilityIdentifier("player.context")
                }
                Button(action: showPlaying) {
                    Text(player.title)
                        .font(Typography.name)
                        .foregroundStyle(Palette.text)
                        .underline(hovering && navigable)
                        .lineLimit(1)
                }
                .buttonStyle(.plain)
                .onHover { hovering = $0 }
                .pointerStyle(navigable ? .link : nil)
                .help(navigable ? String(localized: "Show playing") : "")
                .accessibilityLabel(player.title)
                .accessibilityHint(navigable ? String(localized: "Shows what is playing") : "")
                .accessibilityIdentifier("player.title")
                subtitle
            }
        }
        // Dragged onto a playlist (by the cover: the title and the links are buttons,
        // which keep the mouse), what plays is added to it.
        .onDrag { player.playlistItem.map { TrackDrag($0).itemProvider } ?? NSItemProvider() }
    }

    /// Artist and album (an episode's show), each a link like the title.
    private var subtitle: some View {
        HStack(spacing: 0) {
            ForEach(Array(player.subtitleLinks.enumerated()), id: \.offset) { index, link in
                if index > 0 {
                    Text(verbatim: " — ").foregroundStyle(Palette.text2).accessibilityHidden(true)
                }
                SubtitleLink(link: link, id: "player.subtitle.\(index)")
            }
            if let note = player.subtitleNote {
                Text(verbatim: " · \(note)")
                    .foregroundStyle(Palette.text3)
            }
        }
        .font(Typography.secondary)
        .lineLimit(1)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(player.subtitle)
        .accessibilityIdentifier("player.subtitle")
    }
}

/// One part of the player's second line: shows its artist, album or show when clicked
/// (⌥⌘-click: in a new window), underlined while hovered, like the title.
private struct SubtitleLink: View {
    let link: PlayerLink
    let id: String
    @Environment(WindowModel.self) private var window: WindowModel?
    @State private var hovering = false

    var body: some View {
        let navigable = link.target != nil && window != nil
        Button {
            guard let target = link.target else { return }
            window?.open(target, newWindow: NSEvent.modifierFlags.contains([.command, .option]))
        } label: {
            Text(link.text)
                .foregroundStyle(Palette.text2)
                .underline(hovering && navigable)
        }
        .buttonStyle(.plain)
        .disabled(!navigable)
        .onHover { hovering = $0 }
        .pointerStyle(navigable ? .link : nil)
        .help(navigable ? String(localized: "Show \(link.text)") : "")
        .accessibilityLabel(link.text)
        .accessibilityIdentifier(id)
    }
}
