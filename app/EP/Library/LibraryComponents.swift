import EPAPI
import SwiftUI

/// The three Library list columns, for focus and arrow-key movement between them.
enum LibraryColumn: Hashable {
    case artists, releaseGroups, tracks
}

/// The 14 pt play-state icon (§3.5): its shape carries the state, colour only adds to it
/// (radio excerpt in `--warn`, file missing in `--danger`).
struct PlayStateIcon: View {
    let state: Components.Schemas.PlayState
    /// On a focused selection everything is `--seltext`.
    var emphasized = false

    var body: some View {
        icon
            .frame(width: Metrics.playStateIcon, height: Metrics.playStateIcon)
            .foregroundStyle(emphasized ? Palette.selText : color)
            .accessibilityElement()
            .accessibilityLabel(state.label)
    }

    private var color: Color {
        switch state {
        case .radioExcerpt: Palette.warn
        case .fileMissing: Palette.danger
        default: Palette.text3
        }
    }

    @ViewBuilder private var icon: some View {
        switch state {
        case .file:
            // Filled dot, r3.
            Circle().frame(width: 6, height: 6)
        case .slice:
            // Outlined 11×5 bar with its middle third filled: a range inside one file.
            ZStack {
                RoundedRectangle(cornerRadius: 1.5).strokeBorder(lineWidth: 1.2)
                Rectangle().frame(width: 11 / 3, height: 5)
            }
            .frame(width: 11, height: 5)
        case .radioExcerpt:
            Image(systemName: "dot.radiowaves.left.and.right").font(.system(size: 10, weight: .medium))
        case .linkOnly:
            Image(systemName: "arrow.up.right").font(.system(size: 9, weight: .semibold))
        case .noSource:
            // Dashed circle, r4.
            Circle().stroke(style: StrokeStyle(lineWidth: 1.2, dash: [2, 2])).frame(width: 8, height: 8)
        case .fileMissing:
            Image(systemName: "exclamationmark.circle").font(.system(size: 11, weight: .medium))
        }
    }
}

/// Copies a note link (`[[type:id|Name]]`) to the pasteboard.
@MainActor func copyNoteLink(_ link: String) {
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(link, forType: .string)
}
