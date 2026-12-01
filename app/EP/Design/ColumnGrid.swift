import SwiftUI

/// Lays out its subviews side by side like the CSS grid
/// `grid-template-columns: minmax(min₁, f₁fr) minmax(min₂, f₂fr) …; gap: g` the design uses for
/// the lists, the detail panels and the player bar. Rows that use the same spec at the
/// same width line up, so each detail panel sits under its column. Cells are centred
/// vertically (a cell that fills the height is unaffected), and the grid's first text
/// baseline is its first cell's, so a grid of texts lines up in a `TextRow`. `spans`
/// lets a subview take several columns (and the gaps between them), so a row of fewer
/// cells still lines up with the columns above it.
nonisolated struct ColumnGrid: Layout {
    var spec: ColumnSpec
    /// How many columns each subview takes, in order; nil: one each.
    var spans: [Int]?

    init(spec: ColumnSpec, spans: [Int]? = nil) {
        self.spec = spec
        self.spans = spans
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? spec.minimumWidth
        let height =
            proposal.height
            ?? subviews.map { $0.sizeThatFits(.init(width: nil, height: nil)).height }.max() ?? 0
        return CGSize(width: max(width, spec.minimumWidth), height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let widths = cellWidths(total: bounds.width)
        var x = bounds.minX
        for (subview, width) in zip(subviews, widths) {
            subview.place(
                at: CGPoint(x: x, y: bounds.midY), anchor: .leading,
                proposal: ProposedViewSize(width: width, height: bounds.height)
            )
            x += width + spec.gap
        }
    }

    func explicitAlignment(
        of guide: VerticalAlignment, in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews,
        cache: inout ()
    ) -> CGFloat? {
        guard guide == .firstTextBaseline || guide == .lastTextBaseline, let first = subviews.first else {
            return nil
        }
        let width = cellWidths(total: bounds.width).first ?? bounds.width
        let dimensions = first.dimensions(in: ProposedViewSize(width: width, height: bounds.height))
        return bounds.midY - dimensions.height / 2 + dimensions[guide]
    }

    private func cellWidths(total: CGFloat) -> [CGFloat] {
        Self.widths(total: total, spec: spec, spans: spans)
    }

    /// The cells' widths: the column widths, merged by `spans` (with the gaps between).
    static func widths(total: CGFloat, spec: ColumnSpec, spans: [Int]?) -> [CGFloat] {
        let columns = widths(total: total, spec: spec)
        guard let spans else { return columns }
        var widths: [CGFloat] = []
        var start = 0
        for span in spans where start < columns.count {
            let end = min(start + span, columns.count)
            widths.append(columns[start..<end].reduce(0, +) + spec.gap * CGFloat(end - start - 1))
            start = end
        }
        return widths
    }

    /// Column widths for a total width: free space is shared by fraction; a column whose
    /// share is below its minimum gets the minimum and the rest is shared again (the CSS
    /// "find the size of an fr" algorithm), after the gaps. Below the sum of the minimums,
    /// the minimums.
    static func widths(total: CGFloat, spec: ColumnSpec) -> [CGFloat] {
        let total = total - spec.gap * CGFloat(max(spec.fractions.count - 1, 0))
        var fixed = Set<Int>()
        while true {
            let free = total - fixed.reduce(0) { $0 + spec.minimums[$1] }
            let flex = spec.fractions.indices.filter { !fixed.contains($0) }
            let fractionSum = flex.reduce(0) { $0 + spec.fractions[$1] }
            guard fractionSum > 0, free > 0 else { return spec.minimums }
            let unit = free / fractionSum
            let tooSmall = flex.filter { spec.fractions[$0] * unit < spec.minimums[$0] }
            if tooSmall.isEmpty {
                return spec.fractions.indices.map {
                    fixed.contains($0) ? spec.minimums[$0] : spec.fractions[$0] * unit
                }
            }
            fixed.formUnion(tooSmall)
        }
    }
}
