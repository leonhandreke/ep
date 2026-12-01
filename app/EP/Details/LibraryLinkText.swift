import EPAPI
import SwiftUI

/// A row's artist or title as text; when it is in the Library (`ref`), followed by a small link
/// icon that shows it there (⌥⌘-click: in a new window). Without `ref` the text is in
/// `unlinkedColor`. The Radio tracklist's and the playlist's rows use it.
struct LibraryLinkText: View {
    let text: String
    let ref: EntityRef?
    var font: Font = Typography.body
    let color: Color
    var unlinkedColor: Color? = nil
    let emphasized: Bool
    /// The link's tooltip, "Show artist" / "Show track".
    let label: String
    let id: String

    @Environment(WindowModel.self) private var window: WindowModel?

    var body: some View {
        TextRow(spacing: 4) {
            Text(text)
                .font(font)
                .foregroundStyle(ref == nil ? unlinkedColor ?? color : color)
                .lineLimit(1)
            if let ref {
                Button {
                    window?.open(
                        OpenTarget(entity: ref), newWindow: NSEvent.modifierFlags.contains([.command, .option]))
                } label: {
                    Image(systemName: "link")
                        .font(Typography.glyphAction)
                        .foregroundStyle(emphasized ? Palette.selText : Palette.accent)
                        .frame(width: 16, height: 16)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .pointerStyle(.link)
                .help(label)
                .accessibilityLabel("\(label): \(text)")
                .accessibilityIdentifier(id)
                .centeredOnText()
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

extension EntityRef {
    /// The first credited artist of a recording, as a link target.
    static func firstArtist(of credit: Components.Schemas.ArtistCreditRead) -> EntityRef? {
        credit.names.first.map { EntityRef(type: .artist, id: $0.artistId) }
    }
}
