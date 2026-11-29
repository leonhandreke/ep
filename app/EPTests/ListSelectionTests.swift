import SwiftUI
import Testing

@testable import EP

/// The selection a list shows (`shownSelection`).
@MainActor
@Suite(.timeLimit(.minutes(1)))
struct ListSelectionTests {
    @Test func aListSelectionIsReadWhenAsked() {
        var selected: String? = "a"
        let binding = shownSelection(selected) { selected = $0 }
        #expect(binding.wrappedValue == "a")
        binding.wrappedValue = "b"
        #expect(selected == "b")
        #expect(binding.wrappedValue == "b")
    }
}
