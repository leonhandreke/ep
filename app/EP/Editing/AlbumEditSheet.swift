import AppKit
import EPAPI
import SwiftUI
import UniformTypeIdentifiers

struct AlbumEditSheet: View {
    let id: String
    let onSaved: () -> Void

    @Environment(ServerConnection.self) private var connection
    @Environment(\.dismiss) private var dismiss
    @State private var editor: AlbumEditor?
    @State private var selectedTrack: String?

    var body: some View {
        let editor = editor
        SheetChrome(
            title: String(localized: "Edit Album"), id: "edit.album", phase: editor?.phase ?? .loading,
            error: editor?.error, canSave: editor?.form?.isValid == true && editor?.hasChanges == true,
            isSaving: editor?.isSaving == true, save: save
        ) {
            if let editor { AlbumEditBody(editor: editor, selectedTrack: $selectedTrack) }
        }
        .frame(width: 900)
        .frame(minHeight: 600)
        .task {
            let editor = AlbumEditor(id: id, connection: connection)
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

private struct AlbumEditBody: View {
    @Bindable var editor: AlbumEditor
    @Binding var selectedTrack: String?

    @State private var dropTargeted = false
    @State private var addingTrack = false
    @State private var newTrack = ""

    var body: some View {
        HStack(alignment: .top, spacing: 24) {
            cover
            VStack(alignment: .leading, spacing: 14) {
                if editor.form != nil { form }
                tracks
            }
        }
    }

    // MARK: Cover

    private var cover: some View {
        VStack(spacing: 10) {
            ZStack(alignment: .bottom) {
                Group {
                    if let cover = editor.newCover, let image = NSImage(data: cover.data) {
                        Image(nsImage: image).resizable().scaledToFill()
                    } else {
                        CoverThumbnail(path: editor.coverURL, size: 180, radius: 6)
                    }
                }
                .frame(width: 180, height: 180)
                .clipShape(RoundedRectangle(cornerRadius: 6))
                // Only while an image is dragged over the cover (board 9 shows that state).
                if dropTargeted {
                    Text("Drop image to replace")
                        .font(Typography.meta)
                        .foregroundStyle(.white)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Color.black.opacity(0.55), in: Capsule())
                        .padding(.bottom, 8)
                        .accessibilityHidden(true)
                }
            }
            .overlay(
                RoundedRectangle(cornerRadius: 6)
                    .strokeBorder(Palette.accent, style: StrokeStyle(lineWidth: 2, dash: [5, 3]))
                    .padding(-4)
                    .opacity(dropTargeted ? 1 : 0)
            )
            .dropDestination(for: URL.self) { urls, _ in
                guard let url = urls.first else { return false }
                return useImage(at: url)
            } isTargeted: {
                dropTargeted = $0
            }
            .accessibilityElement()
            .accessibilityLabel("Cover — drop an image to replace")
            .accessibilityIdentifier("edit.album.cover")
            Button("Choose image…", action: chooseImage)
                .frame(maxWidth: .infinity)
                .accessibilityIdentifier("edit.album.chooseImage")
        }
        .frame(width: 180)
    }

    private func chooseImage() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg, .webP]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        _ = useImage(at: url)
    }

    private func useImage(at url: URL) -> Bool {
        // A dropped web link is not an image on this Mac (and must not be fetched here).
        guard url.isFileURL, let type = UTType(filenameExtension: url.pathExtension),
            [UTType.png, .jpeg, .webP].contains(where: type.conforms(to:)),
            let data = try? Data(contentsOf: url)
        else { return false }
        editor.newCover = NewCover(data: data, type: type)
        return true
    }

    // MARK: Form

    @ViewBuilder private var form: some View {
        let form = Binding {
            editor.form!
        } set: {
            editor.form = $0
        }
        VStack(alignment: .leading, spacing: 10) {
            FormRow(label: "Title") {
                TextField("Title", text: form.title)
                    .textFieldStyle(.roundedBorder)
                    .labelsHidden()
                    .accessibilityIdentifier("edit.album.title")
            }
            FormRow(label: "Artist credit") {
                CreditEditor(parts: form.credit, id: "edit.album.credit")
            }
            FormRow(label: "Type") {
                HStack(spacing: 12) {
                    Picker("Type", selection: form.type) {
                        ForEach(Components.Schemas.ReleaseGroupType.allCases, id: \.self) { type in
                            Text(type.displayName).tag(type)
                        }
                    }
                    .labelsHidden()
                    .fixedSize()
                    .accessibilityIdentifier("edit.album.type")
                    Text("Date").font(Typography.body).foregroundStyle(Palette.text2)
                    TextField("YYYY-MM-DD", text: form.date)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 110)
                        .foregroundStyle(PartialDate.isValid(form.wrappedValue.date) ? Palette.text : Palette.danger)
                        .accessibilityLabel("Date")
                        .accessibilityIdentifier("edit.album.date")
                }
            }
            MusicBrainzRow(kind: "release-group", mbid: form.mbid, id: "edit.album")
        }
    }

    // MARK: Tracks

    private var tracks: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("Tracks · drag to reorder").sectionLabelStyle()
                Spacer()
                Button("+ Track") { addingTrack = true }
                    .controlSize(.small)
                    .accessibilityIdentifier("edit.album.addTrack")
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(Palette.side)
            .overlay(alignment: .bottom) { HairlineDivider() }
            List(selection: $selectedTrack) {
                ForEach(Array(editor.tracks.enumerated()), id: \.element.id) { index, row in
                    TrackEditRowView(row: row, number: number(at: index))
                        .tag(row.id)
                        .listRowSeparator(.hidden)
                }
                .onMove { editor.moveTracks(from: $0, to: $1) }
            }
            .listStyle(.plain)
            .environment(\.defaultMinListRowHeight, RowHeight.editTrack)
            .frame(height: min(CGFloat(max(editor.tracks.count, 3)) * RowHeight.editTrack + 8, 240))
            .accessibilityIdentifier("edit.album.tracks")
            if addingTrack {
                TextField("New track title — Return adds it", text: $newTrack)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit {
                        editor.addTrack(newTrack)
                        newTrack = ""
                    }
                    .onExitCommand { addingTrack = false }
                    .padding(8)
                    .accessibilityIdentifier("edit.album.newTrack")
            }
            if let index = editor.tracks.firstIndex(where: { $0.id == selectedTrack }),
                editor.tracks[index].trackID != nil
            {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Credit for track \(number(at: index)) — artists with joining text")
                        .font(Typography.secondary)
                        .foregroundStyle(Palette.text2)
                    CreditEditor(parts: $editor.tracks[index].credit, id: "edit.album.trackCredit")
                }
                .padding(10)
                .background(Palette.selSoft)
            }
        }
        .overlay(RoundedRectangle(cornerRadius: Radius.largeButton).strokeBorder(Palette.line))
        .clipShape(RoundedRectangle(cornerRadius: Radius.largeButton))
    }

    /// The track's number on its disc, as the order now stands.
    private func number(at index: Int) -> Int {
        let disc = editor.tracks[index].disc
        return editor.tracks[...index].filter { $0.disc == disc }.count
    }
}

private struct TrackEditRowView: View {
    let row: TrackEditRow
    let number: Int

    var body: some View {
        TextRow(spacing: 8) {
            Image(systemName: "line.3.horizontal")
                .font(.system(size: 10))
                .foregroundStyle(Palette.text3)
                .frame(width: 18)
                .centeredOnText()
                .accessibilityHidden(true)
            Text(verbatim: "\(number)")
                .monospacedDigit()
                .foregroundStyle(Palette.text3)
                .frame(width: 26, alignment: .trailing)
            Text(row.title).lineLimit(1).frame(maxWidth: .infinity, alignment: .leading)
            Text(Credit.rendered(row.credit))
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(Format.duration(ms: row.lengthMS) ?? "")
                .font(Typography.meta)
                .monospacedDigit()
                .foregroundStyle(Palette.text3)
                .frame(width: 44, alignment: .trailing)
        }
        .font(Typography.body)
        .frame(height: RowHeight.editTrack)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("edit.album.track.\(row.id)")
    }
}
