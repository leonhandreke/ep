import EPAPI
import SwiftUI

/// LINKED FROM: the notes that link here (with the line around each link) and the radio
/// episodes that played this, with play-from-here.
struct LinkedFromSection: View {
    let details: EntityDetails
    let id: String
    let kind: DetailKind

    var body: some View {
        DetailSection(title: String(localized: "Linked from"), id: "\(id).linkedFrom") {
            if details.backlinks.isEmpty && details.radioAppearances.isEmpty {
                Text("Nothing links here yet.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
            }
            if !details.backlinks.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    if isWide {
                        // The Radio panel (§6): "NOTES THAT LINK HERE", rows on a 200 | snippet grid.
                        Text("Notes that link here").sectionLabelStyle()
                            .padding(.vertical, 4)
                            .accessibilityAddTraits(.isHeader)
                    } else {
                        subheading(String(localized: "Notes that link here · \(details.backlinks.count)"))
                    }
                    ForEach(details.backlinks) { backlink in
                        BacklinkRow(backlink: backlink, id: "\(id).backlink.\(backlink.source.id)", wide: isWide)
                    }
                }
            }
            if !details.radioAppearances.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    subheading(kind.radioHeading(details.radioAppearances.count))
                    ForEach(details.radioAppearances) { appearance in
                        RadioAppearanceRow(
                            appearance: appearance, details: details, id: "\(id).radio.\(appearance.id)")
                    }
                }
            }
        }
    }

    /// The Radio view's one full-width panel has room for the name and the snippet side by side.
    private var isWide: Bool {
        switch kind {
        case .show, .episode: true
        default: false
        }
    }

    private func subheading(_ text: String) -> some View {
        Text(text)
            .font(Typography.subheading)
            .foregroundStyle(Palette.text2)
            .padding(.vertical, 4)
            .accessibilityAddTraits(.isHeader)
    }
}

private struct BacklinkRow: View {
    let backlink: Backlink
    let id: String
    /// Type and name in a 200 pt column, the snippets beside them (the Radio panel).
    var wide = false

    @Environment(WindowModel.self) private var window: WindowModel?

    var body: some View {
        Button {
            window?.open(
                OpenTarget(entity: backlink.source), newWindow: NSEvent.modifierFlags.contains([.command, .option]))
        } label: {
            Group {
                if wide {
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        name.frame(width: 200, alignment: .leading)
                        snippets
                    }
                } else {
                    VStack(alignment: .leading, spacing: 2) {
                        name
                        snippets
                    }
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(HoverRowStyle())
        .accessibilityLabel("\(backlink.kind) \(backlink.title): \(backlink.snippets.first?.text ?? "")")
        .accessibilityHint("Opens \(backlink.title)")
        .accessibilityIdentifier(id)
    }

    private var name: some View {
        TextRow(spacing: 6) {
            Text(backlink.kind)
                .font(Typography.badge)
                .tracking(0.4)
                .textCase(.uppercase)
                .foregroundStyle(Palette.text3)
            Text(backlink.title)
                .font(Typography.name)
                .foregroundStyle(Palette.text)
                .lineLimit(1)
        }
    }

    private var snippets: some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(Array(backlink.snippets.enumerated()), id: \.offset) { _, snippet in
                Text(Self.attributed(snippet))
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
        }
    }

    /// The snippet with its link text in `--accent`.
    static func attributed(_ snippet: Backlink.Snippet) -> AttributedString {
        var attributed = AttributedString(snippet.text)
        for range in snippet.highlights {
            // UTF-16 offsets from the API, as NSRange.
            guard let range = Range(range, in: attributed) else { continue }
            attributed[range].foregroundColor = Palette.accent
        }
        return attributed
    }
}

private struct RadioAppearanceRow: View {
    let appearance: RadioAppearance
    let details: EntityDetails
    let id: String

    @Environment(WindowModel.self) private var window: WindowModel?
    @Environment(Player.self) private var player

    var body: some View {
        HStack(spacing: 8) {
            Button(action: play) {
                Image(systemName: "play.fill")
                    .font(Typography.glyphPlaying)
                    .foregroundStyle(Palette.text2)
                    .frame(width: 24, height: 24)
                    .overlay(Circle().strokeBorder(Palette.line))
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(!appearance.canPlay)
            .help("Play the episode from here")
            .accessibilityLabel("Play episode from \(appearance.position ?? String(localized: "the start"))")
            .accessibilityIdentifier("\(id).play")
            .frame(width: 26, alignment: .leading)

            Button(action: open) {
                HStack(alignment: .center, spacing: 8) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(appearance.heading)
                            .font(Typography.body)
                            .foregroundStyle(Palette.text)
                            .lineLimit(1)
                        Text(appearance.played)
                            .font(Typography.secondary)
                            .foregroundStyle(Palette.text3)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    if let position = appearance.position {
                        Text(position)
                            .font(Typography.secondary)
                            .italic(appearance.isEstimated)
                            .monospacedDigit()
                            .foregroundStyle(Palette.text2)
                    }
                }
                .frame(minHeight: RowHeight.linkedFromRadioMin)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(
                "\(appearance.heading), \(appearance.played)\(appearance.position.map { ", at \($0)" } ?? "")"
            )
            .accessibilityHint("Shows the episode")
            .accessibilityIdentifier(id)
        }
        .padding(.horizontal, 8)
        .accessibilityElement(children: .contain)
    }

    private func open() {
        window?.open(
            OpenTarget(entity: EntityRef(type: .radioEpisode, id: appearance.episodeID), episodeTrackID: appearance.id),
            newWindow: NSEvent.modifierFlags.contains([.command, .option]))
    }

    private func play() {
        Task {
            guard let episode = await details.episode(of: appearance) else { return }
            player.playEpisode(episode, from: appearance.id)
        }
    }
}
