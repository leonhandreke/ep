import SwiftUI

/// A list's selection binding. The table keeps the true selection at all times (handing it
/// none while another column has the focus lost clicks: the table and the browser
/// disagreed for a moment and the stale value won); the unfocused list's selected row
/// additionally draws `--selsoft` itself (§3.4 "selection colour logic", `softSelection`).
func shownSelection<ID: Hashable>(
    _ selection: @escaping @autoclosure () -> ID?, set: @escaping (ID?) -> Void
) -> Binding<ID?> {
    Binding(get: { selection() }, set: { set($0) })
}

extension View {
    /// `--selsoft` behind a selected row of a list that does not have the focus.
    func softSelection(_ isSoft: Bool, radius: CGFloat = Radius.row) -> some View {
        listRowBackground(
            isSoft ? RoundedRectangle(cornerRadius: radius).fill(Palette.selSoft).padding(.horizontal, 2) : nil)
    }
}
