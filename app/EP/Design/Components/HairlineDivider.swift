import SwiftUI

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
