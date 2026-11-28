import SwiftUI

/// A list column's 32 pt header: a title (600) and meta (12 pt `--text3`), with room for
/// a trailing control.
struct ColumnHeader<Trailing: View>: View {
    let id: String
    let title: String?
    let meta: String?
    var horizontalPadding: CGFloat = 12
    var metaPlacement = MetaPlacement.trailing
    @ViewBuilder var trailing: Trailing

    /// Where the meta text goes: at the trailing edge ("11 releases · by date"), after
    /// the title ("1997 · Album · …"), or joined to it with a dot ("Name · known from
    /// radio only").
    enum MetaPlacement {
        case trailing, afterTitle, joined
    }

    var body: some View {
        HStack(spacing: 8) {
            TextRow(spacing: metaPlacement == .joined ? 0 : 8) {
                if let title {
                    Text(title)
                        .font(Typography.name)
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                        .layoutPriority(1)
                }
                if metaPlacement == .joined, title != nil, meta != nil {
                    Text(verbatim: " · ")
                        .font(Typography.secondary)
                        .foregroundStyle(Palette.text3)
                }
                if metaPlacement != .trailing { metaText }
                Spacer(minLength: 0)
                if metaPlacement == .trailing { metaText }
            }
            trailing
        }
        .padding(.horizontal, horizontalPadding)
        .frame(maxWidth: .infinity)
        .frame(height: Metrics.columnHeaderHeight)
        .overlay(alignment: .bottom) { HairlineDivider() }
        .accessibilityElement(children: .contain)
        .accessibilityLabel([title, meta].compactMap(\.self).joined(separator: " · "))
        .accessibilityIdentifier("\(id).header")
    }

    @ViewBuilder private var metaText: some View {
        if let meta {
            Text(meta)
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .monospacedDigit()
                .lineLimit(1)
        }
    }
}

extension ColumnHeader where Trailing == EmptyView {
    init(id: String, title: String?, meta: String?) {
        self.init(id: id, title: title, meta: meta) { EmptyView() }
    }
}
