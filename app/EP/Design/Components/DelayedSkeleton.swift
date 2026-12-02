import SwiftUI

/// Loading skeleton rows, shown only once a load has taken longer than
/// `Metrics.skeletonDelay`, so fast loads never flash.
struct DelayedSkeleton: View {
    var rowHeight: CGFloat
    var cover = false
    /// The cover square's side: a row cover's is square-cornered.
    var coverSize = Metrics.coverSmall
    var rows = 8

    @State private var visible = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if visible {
                ForEach(0..<rows, id: \.self) { index in
                    SkeletonRow(index: index, cover: cover, coverSize: coverSize).frame(height: rowHeight)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, Metrics.listInset + Metrics.rowPadding)
        .padding(.top, Metrics.listInset)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .task {
            try? await Task.sleep(for: Metrics.skeletonDelay)
            visible = true
        }
        .accessibilityElement()
        .accessibilityLabel("Loading")
        .accessibilityIdentifier("skeleton")
    }
}

private struct SkeletonRow: View {
    let index: Int
    let cover: Bool
    let coverSize: CGFloat

    private static let widths: [(CGFloat, CGFloat)] = [(0.7, 0.44), (0.5, 0.3), (0.62, 0.38), (0.4, 0.26)]

    var body: some View {
        let (first, second) = Self.widths[index % Self.widths.count]
        GeometryReader { geometry in
            HStack(spacing: 10) {
                if cover {
                    RoundedRectangle(cornerRadius: coverSize >= Metrics.rowCover ? 0 : Radius.coverSmall)
                        .fill(Palette.skel)
                        .frame(width: coverSize, height: coverSize)
                }
                VStack(alignment: .leading, spacing: 5) {
                    RoundedRectangle(cornerRadius: 3).fill(Palette.skel)
                        .frame(width: geometry.size.width * first, height: cover ? 10 : 8)
                    if cover {
                        RoundedRectangle(cornerRadius: 3).fill(Palette.skel)
                            .frame(width: geometry.size.width * second, height: 8)
                    }
                }
            }
            .frame(maxHeight: .infinity)
        }
    }
}
