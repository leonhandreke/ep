import SwiftUI

/// A row that shows a soft background while hovered or pressed.
struct HoverRowStyle: ButtonStyle {
    @State private var hovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .background(
                RoundedRectangle(cornerRadius: Radius.rowLarge)
                    .fill(configuration.isPressed ? Palette.selSoft : hovering ? Palette.chip.opacity(0.6) : .clear)
            )
            .onHover { hovering = $0 }
    }
}
