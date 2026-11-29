import SwiftUI

/// The queue button and volume (plan decision 3).
struct PlayerControls: View {
    @Environment(Player.self) private var player
    @State private var showsQueue = false

    var body: some View {
        @Bindable var player = player
        HStack(spacing: 12) {
            Button {
                showsQueue.toggle()
            } label: {
                HStack(spacing: 3) {
                    Image(systemName: "list.bullet").font(.system(size: 13))
                    if !player.queue.isEmpty {
                        Text(verbatim: "\(player.queue.count)").font(Typography.meta).monospacedDigit()
                    }
                }
                .foregroundStyle(Palette.text2)
                .frame(minWidth: 26, minHeight: 26)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Up next")
            .accessibilityLabel(queueLabel)
            .accessibilityIdentifier("player.queue")
            .popover(isPresented: $showsQueue, arrowEdge: .top) { QueuePopover() }
            HStack(spacing: 6) {
                Image(systemName: "speaker.wave.1")
                    .font(.system(size: 12))
                    .foregroundStyle(Palette.text3)
                    .accessibilityHidden(true)
                Slider(value: $player.volume, in: 0...1)
                    .controlSize(.mini)
                    .frame(width: 90)
                    .accessibilityLabel("Volume")
                    .accessibilityIdentifier("player.volume")
            }
        }
        .fixedSize()
    }

    private var queueLabel: String {
        player.queue.count == 1
            ? String(localized: "Queue — 1 up next") : String(localized: "Queue — \(player.queue.count) up next")
    }
}

/// The queue (plan decision 8): what comes next, each removable, and Clear.
private struct QueuePopover: View {
    @Environment(Player.self) private var player

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Up next · \(player.queue.count)").sectionLabelStyle()
                Spacer()
                Button("Clear") { player.clearQueue() }
                    .controlSize(.small)
                    .disabled(player.queue.isEmpty)
                    .accessibilityIdentifier("player.queue.clear")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            HairlineDivider()
            if player.queue.isEmpty {
                Text("Nothing up next.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
                    .frame(maxWidth: .infinity, minHeight: 60)
                    .accessibilityIdentifier("player.queue.empty")
            } else {
                ScrollView {
                    VStack(spacing: 0) {
                        ForEach(Array(player.queue.enumerated()), id: \.element.id) { index, item in
                            row(item, index: index)
                        }
                    }
                    .padding(4)
                }
                .frame(maxHeight: 320)
            }
        }
        .frame(width: 320)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("player.queue.popover")
    }

    private func row(_ item: PlayItem, index: Int) -> some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(item.title).font(Typography.rowTitle).foregroundStyle(Palette.text).lineLimit(1)
                Text(item.subtitle).font(Typography.meta).foregroundStyle(Palette.text3).lineLimit(1)
            }
            Spacer(minLength: 0)
            Button {
                player.removeFromQueue(item.id)
            } label: {
                Image(systemName: "xmark").font(.system(size: 9, weight: .semibold))
                    .frame(width: 18, height: 18)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .foregroundStyle(Palette.text3)
            .help("Remove from the queue")
            .accessibilityLabel("Remove \(item.title) from the queue")
            .accessibilityIdentifier("player.queue.remove.\(index)")
        }
        .padding(.horizontal, 8)
        .frame(height: RowHeight.releaseGroup)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("player.queue.row.\(index)")
    }
}
