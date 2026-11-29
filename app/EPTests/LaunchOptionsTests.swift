import Foundation
import Testing

@testable import EP

@Suite(.timeLimit(.minutes(1)))
struct LaunchOptionsTests {
    @Test func parsesLaunchWindowSizes() {
        #expect(LaunchOptions.parseSize("1280x800") == CGSize(width: 1280, height: 800))
        #expect(LaunchOptions.parseSize("1280X800") == CGSize(width: 1280, height: 800))
        #expect(LaunchOptions.parseSize("1280") == nil)
        #expect(LaunchOptions.parseSize("0x800") == nil)
        #expect(LaunchOptions.parseSize("wide") == nil)
    }
}
