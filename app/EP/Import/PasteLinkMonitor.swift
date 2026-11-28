import AppKit
import SwiftUI

/// ⌘V anywhere in the main window (§12): with a web link on the pasteboard, and no text
/// field taking the paste, opens the import sheet with the link. A key-down monitor on
/// this view's window, like Space for playback (`PlaybackKeys`).
struct PasteLinkMonitor: NSViewRepresentable {
    let paste: (String) -> Void

    func makeNSView(context: Context) -> MonitorView {
        let view = MonitorView()
        view.paste = paste
        return view
    }

    func updateNSView(_ view: MonitorView, context: Context) {
        view.paste = paste
    }

    final class MonitorView: NSView {
        var paste: ((String) -> Void)?
        private var monitor: Any?

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
                guard let self, self.handles(event) else { return event }
                return nil
            }
        }

        private func handles(_ event: NSEvent) -> Bool {
            guard let window, event.window === window, window.attachedSheet == nil,
                event.modifierFlags.intersection([.command, .option, .control, .shift]) == .command,
                event.charactersIgnoringModifiers == "v",
                !(window.firstResponder is NSText),
                let link = Self.link(on: .general)
            else { return false }
            paste?(link)
            return true
        }

        /// A web link on the pasteboard (a URL, or text that is one).
        static func link(on pasteboard: NSPasteboard) -> String? {
            let text =
                (pasteboard.readObjects(forClasses: [NSURL.self]) as? [URL])?.first?.absoluteString
                ?? pasteboard.string(forType: .string)
            guard let text = text?.trimmingCharacters(in: .whitespacesAndNewlines), !text.contains(where: \.isNewline),
                let url = URL(string: text), ["http", "https"].contains(url.scheme?.lowercased() ?? ""), url.host != nil
            else { return nil }
            return text
        }
    }
}
