import SwiftUI

/// A list row's text colours: `--seltext` on the focused column's selection (emphasized),
/// the design's text colours elsewhere. Rows are told, rather than reading the list's
/// background prominence, which SwiftUI does not set for these rows on macOS 15.
struct RowForeground {
    let emphasized: Bool
    var primary: Color { emphasized ? Palette.selText : Palette.text }
    var tertiary: Color { emphasized ? Palette.selText.opacity(0.85) : Palette.text3 }
    var secondary: Color { emphasized ? Palette.selText.opacity(0.9) : Palette.text2 }
}
