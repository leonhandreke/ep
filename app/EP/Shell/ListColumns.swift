import EPAPI
import SwiftUI

/// The list columns (Library: artists, release groups, tracks — §3.2–3.4; Radio:
/// shows, episodes, tracklist — §6; Playlists: playlists, items).
struct ListColumns: View {
    let section: AppSection

    var body: some View {
        switch section {
        case .library:
            LibraryColumns()
        case .radio:
            RadioColumns()
        case .playlists:
            PlaylistColumns()
        }
    }
}

/// One list column: content and a 1 pt right border.
struct ListColumn<Content: View>: View {
    let id: String
    let label: LocalizedStringKey
    var background = Palette.bg
    var trailingBorder = true
    @ViewBuilder var content: Content

    var body: some View {
        VStack(spacing: 0) { content }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .background(background)
            .overlay(alignment: .trailing) {
                if trailingBorder { HairlineDivider(axis: .vertical) }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel(label)
            .accessibilityIdentifier("\(id).column")
    }
}

/// A 1 pt `--line` separator.
struct HairlineDivider: View {
    var axis: Axis = .horizontal

    var body: some View {
        Rectangle()
            .fill(Palette.line)
            .frame(
                width: axis == .vertical ? Metrics.hairline : nil,
                height: axis == .horizontal ? Metrics.hairline : nil
            )
            .accessibilityHidden(true)
    }
}
