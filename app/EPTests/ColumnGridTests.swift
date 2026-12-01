import Foundation
import Testing

@testable import EP

@Suite(.timeLimit(.minutes(1)))
struct ColumnGridTests {
    @Test func sharesWidthByFractionAboveTheMinimums() {
        #expect(ColumnGrid.widths(total: 2000, spec: .library) == [500, 600, 900])
    }

    @Test func holdsColumnsAtTheirMinimumAndSharesTheRest() {
        // 1200 by 25/30/45 would give the first column 300 and the last 540; at 1150 the
        // first share (287.5) is below 300, so it is held there and 850 is shared 30:45.
        #expect(ColumnGrid.widths(total: 1150, spec: .library).map { $0.rounded() } == [300, 340, 510])
        #expect(ColumnGrid.widths(total: 900, spec: .library) == [300, 340, 460])
    }

    @Test func leavesTheGapsOutOfTheShares() {
        // Player bar: 3fr/5fr/2fr with 16 pt gaps.
        #expect(ColumnGrid.widths(total: 1232, spec: .playerBar) == [360, 600, 240])
        #expect(ColumnSpec.playerBar.minimumWidth == 912)
    }

    @Test func mergesSpannedColumnsWithTheGapsBetween() {
        #expect(ColumnGrid.widths(total: 2000, spec: .library, spans: [2, 1]) == [1100, 900])
        #expect(ColumnGrid.widths(total: 1232, spec: .playerBar, spans: [1, 2]) == [360, 856])
        #expect(ColumnGrid.widths(total: 2000, spec: .library, spans: nil) == [500, 600, 900])
    }
}
