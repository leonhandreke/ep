import AppKit
import EPAPI
import SwiftUI
import UniformTypeIdentifiers

struct ArtistEditSheet: View {
    let id: String
    let onSaved: () -> Void

    @Environment(ServerConnection.self) private var connection
    @Environment(\.dismiss) private var dismiss
    @State private var editor: ArtistEditor?

    var body: some View {
        SheetChrome(
            title: String(localized: "Edit Artist"), id: "edit.artist", phase: editor?.phase ?? .loading,
            error: editor?.error, canSave: editor?.form?.isValid == true && editor?.hasChanges == true,
            isSaving: editor?.isSaving == true, save: save
        ) {
            if let editor, editor.form != nil { ArtistFields(editor: editor) }
        }
        .frame(width: 560)
        .task {
            let editor = ArtistEditor(id: id, connection: connection)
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

private struct ArtistFields: View {
    @Bindable var editor: ArtistEditor

    var body: some View {
        let form = Binding {
            editor.form!
        } set: {
            editor.form = $0
        }
        VStack(alignment: .leading, spacing: 10) {
            FormRow(label: "Name") {
                TextField("Name", text: form.name)
                    .textFieldStyle(.roundedBorder).labelsHidden()
                    .accessibilityIdentifier("edit.artist.name")
            }
            FormRow(label: "Sort name") {
                TextField("Sort name", text: form.sortName)
                    .textFieldStyle(.roundedBorder).labelsHidden()
                    .accessibilityIdentifier("edit.artist.sortName")
            }
            FormRow(label: "Disambiguation") {
                TextField("e.g. Venezuelan producer", text: form.disambiguation)
                    .textFieldStyle(.roundedBorder).labelsHidden()
                    .accessibilityIdentifier("edit.artist.disambiguation")
            }
            FormRow(label: "Type") {
                Picker("Type", selection: form.type) {
                    Text("Not set").tag(Components.Schemas.ArtistType?.none)
                    Text("Person").tag(Components.Schemas.ArtistType?.some(.person))
                    Text("Group").tag(Components.Schemas.ArtistType?.some(.group))
                    Text("Other").tag(Components.Schemas.ArtistType?.some(.other))
                }
                .labelsHidden()
                .fixedSize()
                .accessibilityIdentifier("edit.artist.type")
            }
            MusicBrainzRow(kind: "artist", mbid: form.mbid, id: "edit.artist")
        }
    }
}
