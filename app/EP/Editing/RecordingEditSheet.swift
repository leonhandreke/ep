import AppKit
import EPAPI
import SwiftUI
import UniformTypeIdentifiers

struct RecordingEditSheet: View {
    let id: String
    let onSaved: () -> Void

    @Environment(ServerConnection.self) private var connection
    @Environment(\.dismiss) private var dismiss
    @State private var editor: RecordingEditor?

    var body: some View {
        SheetChrome(
            title: String(localized: "Edit Track"), id: "edit.track", phase: editor?.phase ?? .loading,
            error: editor?.error, canSave: editor?.form?.isValid == true && editor?.hasChanges == true,
            isSaving: editor?.isSaving == true, save: save
        ) {
            if let editor, editor.form != nil { RecordingFields(editor: editor) }
        }
        .frame(width: 600)
        .task {
            let editor = RecordingEditor(id: id, connection: connection)
            self.editor = editor
            await editor.load()
        }
    }

    private func save() {
        guard let editor else { return }
        Task {
            if await editor.save() {
                onSaved()
                dismiss()
            }
        }
    }
}

private struct RecordingFields: View {
    @Bindable var editor: RecordingEditor

    var body: some View {
        let form = Binding {
            editor.form!
        } set: {
            editor.form = $0
        }
        VStack(alignment: .leading, spacing: 10) {
            FormRow(label: "Title") {
                TextField("Title", text: form.title)
                    .textFieldStyle(.roundedBorder).labelsHidden()
                    .accessibilityIdentifier("edit.track.title")
            }
            FormRow(label: "Artist credit") {
                CreditEditor(parts: form.credit, id: "edit.track.credit")
            }
            FormRow(label: "Length") {
                TextField("4:15", text: form.length)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 90)
                    .foregroundStyle(LengthText.parse(form.wrappedValue.length) == nil ? Palette.danger : Palette.text)
                    .accessibilityLabel("Length")
                    .accessibilityIdentifier("edit.track.length")
            }
            MusicBrainzRow(kind: "recording", mbid: form.mbid, id: "edit.track")
            Text("A track is its recording: the title, credit and length show on every album and radio excerpt of it.")
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}
