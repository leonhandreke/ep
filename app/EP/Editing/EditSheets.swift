import AppKit
import EPAPI
import SwiftUI
import UniformTypeIdentifiers

/// The edit sheet for an artist, an album or a track (board 9; decision 6). Saving sends
/// only what changed; `onSaved` reloads what the window shows.
struct EditSheet: View {
    let target: EditTarget
    let onSaved: () -> Void

    var body: some View {
        switch target {
        case .releaseGroup(let id): AlbumEditSheet(id: id, onSaved: onSaved)
        case .artist(let id): ArtistEditSheet(id: id, onSaved: onSaved)
        case .recording(let id): RecordingEditSheet(id: id, onSaved: onSaved)
        }
    }
}

// MARK: - Chrome

/// A sheet's frame: title, body, and the footer "Changes stay in EP — audio files are
/// never rewritten." with Cancel and "Save ⌘S".
struct SheetChrome<Content: View>: View {
    let title: String
    let id: String
    let phase: SheetPhase
    var error: String?
    var saveTitle: LocalizedStringKey = "Save"
    var canSave: Bool
    var isSaving: Bool
    let save: () -> Void
    @ViewBuilder var content: Content

    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            Text(title)
                .font(Typography.sheetHeading)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 24)
                .padding(.top, 18)
            Group {
                switch phase {
                case .loading:
                    ProgressView().controlSize(.small).frame(maxWidth: .infinity, minHeight: 160)
                case .failed(let message):
                    ColumnMessage(id: id, text: message).frame(minHeight: 160)
                case .ready:
                    content
                }
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 18)
            // The form sits under the heading and the footer at the bottom, whatever the
            // sheet's height.
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            footer
        }
        .background(Palette.bg)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(id)
    }

    private var footer: some View {
        HStack(spacing: 8) {
            if let error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .lineLimit(2)
                    .accessibilityIdentifier("\(id).error")
            } else {
                Text("Changes stay in EP — audio files are never rewritten.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
            }
            Spacer(minLength: 8)
            if isSaving { ProgressView().controlSize(.small) }
            Button("Cancel", role: .cancel) { dismiss() }
                .keyboardShortcut(.cancelAction)
                .accessibilityIdentifier("\(id).cancel")
            Button(action: save) {
                Text(saveTitle) + Text(verbatim: "  ⌘S").foregroundStyle(.secondary)
            }
            .keyboardShortcut("s", modifiers: .command)
            .buttonStyle(.borderedProminent)
            .disabled(!canSave || isSaving)
            .accessibilityLabel(Text(saveTitle))
            .accessibilityIdentifier("\(id).save")
        }
        .padding(.horizontal, 24)
        .frame(height: 56)
        .background(Palette.side)
        .overlay(alignment: .top) { HairlineDivider() }
    }
}

/// A form row: right-aligned label in a 110 pt column, then the control.
struct FormRow<Content: View>: View {
    let label: LocalizedStringKey
    @ViewBuilder var content: Content

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(Typography.body)
                .foregroundStyle(Palette.text2)
                .frame(width: 110, alignment: .trailing)
            content.frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// "release-group · 3c1c…a92e" with Detach (clears the MusicBrainz ID on Save).
struct MusicBrainzRow: View {
    let kind: String
    @Binding var mbid: String?
    let id: String

    var body: some View {
        FormRow(label: "MusicBrainz") {
            if let mbid {
                HStack(spacing: 8) {
                    Text(verbatim: "\(kind) · \(mbid.prefix(4))…\(mbid.suffix(4))")
                        .font(Typography.mono)
                        .foregroundStyle(Palette.text2)
                        .help(mbid)
                        .textSelection(.enabled)
                    Button("Detach") { self.mbid = nil }
                        .controlSize(.small)
                        .help("Forget the MusicBrainz ID (on Save)")
                        .accessibilityIdentifier("\(id).detach")
                }
            } else {
                Text("Not linked").font(Typography.secondary).foregroundStyle(Palette.text3)
            }
        }
    }
}
