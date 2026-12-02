import SwiftUI

/// Previous, play/pause and next; a radio episode (or excerpt) has −10 s and +10 s on
/// either side.
struct Transport: View {
    @Environment(Player.self) private var player

    var body: some View {
        let hasEntries = player.current?.entries.isEmpty == false
        let isEpisode = player.current?.isEpisode == true
        HStack(spacing: 14) {
            if isEpisode {
                Button {
                    player.skip(by: -Player.skipMS)
                } label: {
                    Image(systemName: "gobackward.10").font(Typography.glyph)
                }
                .accessibilityLabel("Back 10 seconds")
                .help("Back 10 seconds")
                .accessibilityIdentifier("player.back10")
            }

            Button {
                player.previous()
            } label: {
                Image(systemName: "backward.end.fill").font(Typography.glyph)
            }
            .accessibilityLabel(hasEntries ? "Previous track" : "Previous")
            .help(hasEntries ? "Previous track" : "Previous")
            .accessibilityIdentifier("player.previous")

            Button {
                player.togglePlayPause()
            } label: {
                Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                    .font(Typography.glyphSmall)
                    .foregroundStyle(Palette.bg)
                    .frame(width: 28, height: 28)
                    .background(Palette.text, in: Circle())
                    .opacity(player.isLoading ? 0.5 : 1)
            }
            .accessibilityLabel(player.isPlaying ? "Pause (Space)" : "Play (Space)")
            .accessibilityIdentifier("player.playPause")

            Button {
                player.next()
            } label: {
                Image(systemName: "forward.end.fill").font(Typography.glyph)
            }
            .accessibilityLabel(hasEntries ? "Next track" : "Next")
            .help(hasEntries ? "Next track" : "Next")
            .accessibilityIdentifier("player.next")

            if isEpisode {
                Button {
                    player.skip(by: Player.skipMS)
                } label: {
                    Image(systemName: "goforward.10").font(Typography.glyph)
                }
                .accessibilityLabel("Forward 10 seconds")
                .help("Forward 10 seconds")
                .accessibilityIdentifier("player.forward10")
            }
        }
        .buttonStyle(.plain)
        .foregroundStyle(Palette.text2)
    }
}

struct ScrubberRow: View {
    @Environment(Player.self) private var player

    var body: some View {
        HStack(spacing: 8) {
            Text(Format.duration(ms: player.elapsedMS) ?? "")
                .frame(minWidth: 34, alignment: .trailing)
                .accessibilityIdentifier("player.elapsed")
            Scrubber()
            Text("−\(Format.duration(ms: player.remainingMS) ?? "")")
                .frame(minWidth: 34, alignment: .leading)
                .accessibilityIdentifier("player.remaining")
        }
        .font(Typography.meta)
        .monospacedDigit()
        .foregroundStyle(Palette.text2)
    }
}

/// The scrubber: a 4 pt track with neutral progress; for long files the current entry's
/// range as an accent band and a thin 2×8 pt mark per entry, faded for an estimated time,
/// with a tooltip on hover.
private struct Scrubber: View {
    @Environment(Player.self) private var player
    @State private var dragMS: Int?
    @State private var hovered: PlayItem.Entry?
    @State private var hoverX: CGFloat = 0

    private static let height: CGFloat = 14

    var body: some View {
        let range = player.scrubberRange
        let item = player.current
        let marks =
            (item?.coversWholeFile == true ? item?.entries : nil)?.filter { $0.startMS > range.lowerBound } ?? []
        GeometryReader { geometry in
            let width = geometry.size.width
            let x = { (ms: Int) -> CGFloat in
                let span = CGFloat(max(range.upperBound - range.lowerBound, 1))
                return min(max(CGFloat(ms - range.lowerBound) / span, 0), 1) * width
            }
            ZStack(alignment: .leading) {
                Capsule().fill(Palette.line).frame(height: 4)
                Capsule().fill(Palette.text2).frame(width: x(dragMS ?? player.positionMS), height: 4)
                if let band {
                    RoundedRectangle(cornerRadius: 2)
                        .fill(Palette.accent.opacity(0.35))
                        .frame(width: max(x(band.upperBound) - x(band.lowerBound), 2), height: 8)
                        .offset(x: x(band.lowerBound))
                }
                ForEach(marks) { mark in
                    RoundedRectangle(cornerRadius: 1)
                        .fill(Palette.text3.opacity(mark.isEstimated ? 0.5 : 1))
                        .frame(width: 2, height: 8)
                        .offset(x: x(mark.startMS) - 1)
                }
            }
            .frame(width: width, height: Self.height)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { dragMS = ms(at: $0.location.x, width: width, range: range) }
                    .onEnded {
                        player.seek(to: ms(at: $0.location.x, width: width, range: range))
                        dragMS = nil
                    }
            )
            .onContinuousHover { phase in
                switch phase {
                case .active(let point):
                    let nearest = marks.min { abs(x($0.startMS) - point.x) < abs(x($1.startMS) - point.x) }
                    hovered = nearest.flatMap { abs(x($0.startMS) - point.x) <= 5 ? $0 : nil }
                    hoverX = hovered.map { x($0.startMS) } ?? 0
                case .ended:
                    hovered = nil
                }
            }
            .overlay(alignment: .topLeading) {
                if let hovered {
                    let markX = hoverX
                    MarkTooltip(entry: hovered)
                        .fixedSize()
                        .alignmentGuide(.leading) { $0.width / 2 - markX }
                        .alignmentGuide(.top) { $0.height + 6 }
                        .allowsHitTesting(false)
                }
            }
        }
        .frame(height: Self.height)
        .zIndex(1)
        .accessibilityElement()
        .accessibilityLabel(accessibilityLabel(marks: marks))
        .accessibilityValue(
            "\(Format.duration(ms: player.elapsedMS) ?? "") of \(Format.duration(ms: range.upperBound - range.lowerBound) ?? "")"
        )
        .accessibilityAdjustableAction { direction in
            switch direction {
            case .increment: player.skip(by: Player.skipMS)
            case .decrement: player.skip(by: -Player.skipMS)
            @unknown default: break
            }
        }
        .accessibilityIdentifier("player.scrubber")
    }

    /// The current entry's range on an episode's scrubber, or a lone range's span.
    private var band: ClosedRange<Int>? {
        guard let item = player.current, item.coversWholeFile else { return nil }
        if item.isEpisode, let entry = player.currentEntry {
            let end = entry.endMS ?? item.entry(after: entry.startMS)?.startMS ?? player.scrubberRange.upperBound
            return entry.startMS...max(end, entry.startMS)
        }
        if case .singleFile = item.kind, item.entries.count == 1, let end = item.spanEndMS {
            return item.startMS...max(end, item.startMS)
        }
        return nil
    }

    private func ms(at x: CGFloat, width: CGFloat, range: ClosedRange<Int>) -> Int {
        let fraction = min(max(x / max(width, 1), 0), 1)
        return range.lowerBound + Int(fraction * CGFloat(range.upperBound - range.lowerBound))
    }

    private func accessibilityLabel(marks: [PlayItem.Entry]) -> String {
        guard let item = player.current else { return String(localized: "Scrubber") }
        let estimated = marks.filter(\.isEstimated).count
        if item.isEpisode {
            let count = item.entries.count
            return estimated > 0
                ? String(localized: "Episode scrubber, \(count) tracklist marks, \(estimated) estimated")
                : String(localized: "Episode scrubber, \(count) tracklist marks")
        }
        if case .singleFile = item.kind {
            return String(localized: "Scrubber over the whole file, \(item.entries.count) track marks")
        }
        return String(localized: "Scrubber")
    }
}

/// "~58:40 · Jon Hassell — Dreamworld (time estimated)", inverted.
private struct MarkTooltip: View {
    let entry: PlayItem.Entry

    var body: some View {
        let time = (entry.isEstimated ? "~" : "") + (Format.duration(ms: entry.startMS) ?? "")
        let suffix = entry.isEstimated ? String(localized: " (time estimated)") : ""
        Text(verbatim: "\(time) · \(entry.artist) — \(entry.title)\(suffix)")
            .font(Typography.meta)
            .monospacedDigit()
            .foregroundStyle(Palette.bg)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(Palette.text, in: RoundedRectangle(cornerRadius: Radius.button))
            .accessibilityIdentifier("player.scrubber.tooltip")
    }
}
