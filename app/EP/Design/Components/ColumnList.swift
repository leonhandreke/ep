import SwiftUI

/// What a list column shows for a list that loads as a whole: its list once it has rows;
/// while it has none, the skeleton (loading), the failure with Retry, or the empty text
/// (loaded and empty). An idle column shows the skeleton too, or, in the first column of
/// a view (which is idle only while there is no server), the connection's status.
struct ColumnContent<Content: View>: View {
    let id: String
    let phase: LoadPhase
    let isEmpty: Bool
    let emptyText: String
    let rowHeight: CGFloat
    var cover = false
    var idleShowsConnection = false
    let retry: () -> Void
    @ViewBuilder var content: Content

    var body: some View {
        if isEmpty {
            switch phase {
            case .idle where idleShowsConnection: ConnectionStatusText()
            case .loading, .idle: DelayedSkeleton(rowHeight: rowHeight, cover: cover)
            case .failed(let message): ColumnMessage(id: id, text: message, retry: retry)
            case .loaded: ColumnMessage(id: id, text: emptyText)
            }
        } else {
            content
        }
    }
}

extension View {
    /// The list setup of a list column: inset style without its background, rows at least
    /// `rowHeight` high, the column's focus, and ← / → moving to the column beside it.
    func columnList<Column: Hashable>(
        rowHeight: CGFloat, focus: FocusState<Column?>.Binding, equals column: Column,
        moveLeft: (() -> Void)? = nil, moveRight: (() -> Void)? = nil
    ) -> some View {
        columnListStyle(rowHeight: rowHeight)
            .focused(focus, equals: column)
            .onArrow(.leftArrow, moveLeft)
            .onArrow(.rightArrow, moveRight)
    }

    /// The list setup of a list column that has a focus of its own (no columns beside it
    /// to move to by keyboard).
    func columnList(rowHeight: CGFloat, focused: FocusState<Bool>.Binding) -> some View {
        columnListStyle(rowHeight: rowHeight).focused(focused)
    }

    /// A list column's row: no separator, no vertical inset, and the column's horizontal
    /// insets.
    func columnRow(leading: CGFloat = 0, trailing: CGFloat = 0) -> some View {
        listRowInsets(EdgeInsets(top: 0, leading: leading, bottom: 0, trailing: trailing))
            .listRowSeparator(.hidden)
    }

    private func columnListStyle(rowHeight: CGFloat) -> some View {
        listStyle(.inset)
            .scrollContentBackground(.hidden)
            .environment(\.defaultMinListRowHeight, rowHeight)
    }

    @ViewBuilder private func onArrow(_ key: KeyEquivalent, _ move: (() -> Void)?) -> some View {
        if let move {
            onKeyPress(key) {
                move()
                return .handled
            }
        } else {
            self
        }
    }
}
