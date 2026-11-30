import SwiftUI

/// The empty library on first launch (§11.1): "Nothing here yet", with Import… and
/// Repositories… (Settings: scan what is in the server's repositories), and the ⌘V hint. Shown in place of the Library's columns and panels
/// while the server reports nothing in the library.
struct EmptyLibraryView: View {
    let importer: () -> Void

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "music.note")
                .font(.system(size: 44, weight: .light))
                .foregroundStyle(Palette.text3)
                .accessibilityHidden(true)
            Text("Nothing here yet")
                .font(Typography.emptyHeading)
                .foregroundStyle(Palette.text)
                .accessibilityAddTraits(.isHeader)
            Text("Import from a link, or scan the server’s repositories for albums that are already there.")
                .font(Typography.body)
                .foregroundStyle(Palette.text2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 300)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Button("Import…", action: importer)
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
                    .accessibilityIdentifier("empty.import")
                SettingsLink { Text("Repositories…") }
                    .accessibilityIdentifier("empty.repositories")
            }
            .controlSize(.large)
            .padding(.top, 4)
            Text("or paste a link anywhere with ⌘V")
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("empty.library")
    }
}
