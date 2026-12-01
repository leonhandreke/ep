import XCTest

/// The Radio view: open a show and an episode, play the episode from an entry, and see
/// the player move on and the current entry follow, in the bar and in the tracklist.
final class RadioFlowTests: EPUITestCase {
    func testPlayFromAnEntryAndTheCurrentEntryFollows() throws {
        let app = try launchConnected()
        let player = app.element("player.bar")
        app.element("toolbar.section").radioButtons["Radio"].click()
        waitFor(app.row("shows", id: Seed.lateNightTapes)).click()
        waitFor(app.row("episodes", id: Seed.nightShift)).click()
        waitForText("Homage to the night shift", in: app.element("tracklist.header"))

        // Entry 1 (Jóga, 0:05–0:15) of the Ogg Opus episode: the decoding engine plays it.
        // (Double-click on the time: the artist and title of a matched entry are links.)
        let first = waitFor(app.row("tracklist", id: Seed.nightShiftTrack1))
        first.coordinate(withNormalizedOffset: CGVector(dx: 0.04, dy: 0.5)).doubleClick()
        waitForText("Jóga", in: player.element("player.title"))
        waitForText("Late Night Tapes", in: player.element("player.context"))
        waitForText("Pause (Space)", in: player.element("player.playPause"))
        waitForText("Now playing", in: first)

        // Ten seconds on, entry 2 (Loose Tone) plays: the bar and the tracklist follow.
        let second = app.row("tracklist", id: Seed.nightShiftTrack2)
        waitForText("Loose Tone", in: player.element("player.title"), timeout: 20)
        waitForText("0:1", in: player.element("player.elapsed"))
        waitForText("Now playing", in: second)

        // From the Library, Show playing (⌘L) comes back to the episode at that entry.
        app.element("toolbar.section").radioButtons["Library"].click()
        waitForAbsence(second)
        app.typeKey("l", modifierFlags: .command)
        waitFor(app.row("tracklist", id: Seed.nightShiftTrack2))
        app.typeKey(" ", modifierFlags: [])
        waitForText("Play (Space)", in: player.element("player.playPause"))
    }

    /// A matched entry's title link shows its recording in the Library: entry 3, "Ever
    /// New", a loose recording known only from radio, under its artist's Loose tracks,
    /// selected (the radio-only toggle off: it only filters the artists column).
    func testTheTitleLinkShowsTheTrackInTheLibrary() throws {
        let app = try launchConnected()
        app.element("toolbar.section").radioButtons["Radio"].click()
        waitFor(app.row("shows", id: Seed.lateNightTapes)).click()
        waitFor(app.row("episodes", id: Seed.nightShift)).click()
        // The links are folded into the row for VoiceOver (actions), so the title's link
        // icon is clicked where it is drawn: after "Ever New", 432 pt into the row at the
        // harness's window size.
        let entry = waitFor(app.row("tracklist", id: Seed.nightShiftTrack3))
        entry.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0.5)).withOffset(CGVector(dx: 432, dy: 0)).click()

        waitForText("Beverly Glenn-Copeland", in: app.element("releaseGroups.header"))
        waitFor(app.element("releaseGroups.row.looseTracks"))
        waitForText("Loose tracks", in: app.element("tracks.header"))
        waitFor(app.row("tracks", id: Seed.everNew))
        waitForText("Ever New", in: app.element("detail.track.title"))
    }
}
