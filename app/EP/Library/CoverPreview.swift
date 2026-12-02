import AppKit
import SwiftUI

extension View {
    /// Hovering this cover a moment (`Metrics.coverPreviewDelay`) shows `path`'s image large
    /// beside it (`.top`: above it); moving off hides it. Nothing shows without a cover.
    func coverPreview(_ path: String?, edge: VerticalEdge? = nil) -> some View {
        modifier(CoverPreview(path: path, edge: edge))
    }
}

/// The large cover floats in a `FloatingPopup` that lets the mouse through, so it neither
/// takes the keyboard nor ends the hover; it is never clipped by the list it is in.
private struct CoverPreview: ViewModifier {
    let path: String?
    let edge: VerticalEdge?

    @Environment(CoverImages.self) private var covers
    @Environment(ServerConnection.self) private var connection
    @State private var popup = FloatingPopup()
    @State private var anchor: NSView?
    @State private var hovering = false

    func body(content: Content) -> some View {
        content
            .background(PopupAnchor { anchor = $0 })
            .onHover { hovering = $0 }
            .task(id: PreviewState(path: path, hovering: hovering)) {
                guard hovering, path != nil else { return popup.hide() }
                if !popup.isShown {
                    try? await Task.sleep(for: Metrics.coverPreviewDelay)
                    guard !Task.isCancelled else { return }
                }
                show()
            }
            .onDisappear { popup.hide() }
    }

    private func show() {
        guard let anchor, let window = anchor.window, let frame = anchor.screenFrame else { return }
        let size = Metrics.coverPreview
        popup.show(
            PopupCard(radius: Radius.cover) {
                CoverThumbnail(path: path, size: size, radius: 0)
            }
            .environment(covers)
            .environment(connection),
            size: CGSize(width: size, height: size), beside: frame, edge: edge, in: window
        )
    }
}

private struct PreviewState: Equatable {
    let path: String?
    let hovering: Bool
}
