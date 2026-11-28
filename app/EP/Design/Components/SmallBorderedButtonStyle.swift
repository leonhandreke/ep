import SwiftUI

/// The design's small bordered button: height 22, padding 0 10, 1 pt border, radius 5,
/// 12 pt.
struct SmallBorderedButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Typography.secondary)
            .foregroundStyle(isEnabled ? Palette.text : Palette.text3)
            .padding(.horizontal, 10)
            .frame(height: Metrics.smallButtonHeight)
            .background(
                configuration.isPressed ? Palette.chip : Palette.bg, in: RoundedRectangle(cornerRadius: Radius.row)
            )
            .overlay(RoundedRectangle(cornerRadius: Radius.row).strokeBorder(Palette.line, lineWidth: Metrics.hairline))
            .contentShape(Rectangle())
    }
}
