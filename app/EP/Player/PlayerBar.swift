import SwiftUI

/// The player bar (§3.8, board 3): 60 pt in every state; `--bar`, top border, on the
/// 3fr/5fr/2fr grid. Left: the cover filling the bar's corner, context line, title, artist
/// and album (each navigates). Centre: transport over the scrubber with elapsed and
/// remaining time. Right: queue, volume. Instead of what plays it can show why a track did
/// not play, or that nothing plays.
struct PlayerBar: View {
    /// Shows what plays in this window's Library (title click, ⌘L).
    let showPlaying: () -> Void

    @Environment(Player.self) private var player

    var body: some View {
        Group {
            if let notice = player.notice {
                HStack(spacing: 16) {
                    NoticeView(notice: notice)
                    PlayerControls()
                }
                .padding(.leading, 16)
            } else if player.current != nil {
                ColumnGrid(spec: .playerBar) {
                    NowPlayingInfo(showPlaying: showPlaying)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                    VStack(spacing: 4) {
                        Transport()
                        ScrubberRow()
                            .frame(maxWidth: 640)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    PlayerControls()
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .trailing)
                }
            } else {
                HStack(spacing: 16) {
                    NothingPlaying()
                    PlayerControls()
                }
            }
        }
        // The cover sits flush in the left corner; the other states pad themselves.
        .padding(.trailing, 16)
        .frame(height: Metrics.playerBarHeight)
        .frame(maxWidth: .infinity)
        .background(Palette.bar)
        .overlay(alignment: .top) { HairlineDivider() }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Player")
        .accessibilityIdentifier("player.bar")
    }
}

// MARK: - States

/// Board 3, "nothing playing".
private struct NothingPlaying: View {
    var body: some View {
        HStack(spacing: 12) {
            CoverThumbnail(path: nil, size: Metrics.playerCover, radius: 0)
            Text("Double-click or press Return on a track to play.")
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .lineLimit(2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("player.nothingPlaying")
    }
}

/// Board 3, "tried to play a link-only track", and the like for a missing file, no
/// source, or a failure.
private struct NoticeView: View {
    let notice: Player.Notice
    @Environment(\.openURL) private var openURL
    @Environment(WindowModel.self) private var window: WindowModel?

    var body: some View {
        HStack(spacing: 10) {
            icon.frame(width: 22).accessibilityHidden(true)
            message
                .font(Typography.body)
                .foregroundStyle(Palette.text)
                .lineLimit(2)
                .accessibilityIdentifier("player.notice.text")
            if case .linkOnly(_, let kind, let url) = notice {
                Button("Open in \(kind.displayName)") { openURL(url) }
                    .controlSize(.small)
                    .accessibilityIdentifier("player.notice.open")
                Button("Import…") { window?.openImport(link: url.absoluteString) }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)
                    .disabled(window == nil)
                    .accessibilityIdentifier("player.notice.import")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("player.notice")
    }

    @ViewBuilder private var icon: some View {
        switch notice {
        case .linkOnly:
            Image(systemName: "arrow.up.right").font(.system(size: 15, weight: .semibold)).foregroundStyle(
                Palette.text3)
        case .fileMissing, .failed:
            Image(systemName: "exclamationmark.circle").font(Typography.glyphLarge).foregroundStyle(Palette.danger)
        case .noSource:
            Image(systemName: "circle.dashed").font(Typography.glyphLarge).foregroundStyle(Palette.text3)
        }
    }

    private var message: Text {
        switch notice {
        case .linkOnly(let title, let kind, _):
            Text("\(Text(title).bold()) has no audio here — only a \(kind.displayName) link.")
        case .fileMissing(let title):
            Text("\(Text(title).bold()) can’t play — its file is missing.")
        case .noSource(let title):
            Text("\(Text(title).bold()) has no audio here.")
        case .failed(let title, let reason):
            Text("\(Text(title).bold()) stopped: \(reason)")
        }
    }
}
