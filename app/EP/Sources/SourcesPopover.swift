import AppKit
import EPAPI
import SwiftUI

/// The sources popover (board 5, §3.6; decision 6: the track's state icon or "Sources…"):
/// "Sources for “Jóga”", a radio group of the recording's sources (kind, codec chip,
/// provenance; path, episode range or link), the chosen one on `--selsoft`. Links cannot
/// be the playing source. Add source… (a link) at the bottom.
struct SourcesPopover: View {
    let title: String
    /// Kept for the popover's life (a new one handed in on a redraw is dropped).
    @State private var store: SourcesStore
    @State private var adding = false
    @State private var link = ""

    init(title: String, store: SourcesStore) {
        self.title = title
        _store = State(initialValue: store)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Sources for “\(title)”")
                    .font(Typography.panelTitle)
                    .foregroundStyle(Palette.text)
                Text(subtitle)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
            }
            .padding(.horizontal, 14)
            .padding(.top, 14)
            .padding(.bottom, 8)

            options
                .padding(.horizontal, 8)
                .padding(.bottom, 8)

            if let error = store.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .padding(.horizontal, 14)
                    .padding(.bottom, 8)
                    .accessibilityIdentifier("sources.error")
            }
            if adding { addRow }
            footer
        }
        .frame(width: 450)
        .background(Palette.bg)
        .onAppear { store.load() }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("sources.popover")
    }

    private var subtitle: String {
        let count = store.sources.count
        let sources = count == 1 ? String(localized: "1 source") : String(localized: "\(count) sources")
        return String(localized: "Recording · \(sources) · choose which one plays")
    }

    @ViewBuilder private var options: some View {
        switch store.phase {
        case .failed(let message):
            ColumnMessage(id: "sources", text: message) { store.load() }.frame(height: 80)
        case .loaded where store.sources.isEmpty:
            Text("No sources — metadata only.")
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .padding(.horizontal, 6)
        default:
            VStack(spacing: 2) {
                ForEach(store.sources, id: \.source.id) { source in
                    SourceOption(source: source, chosen: source.source.id == store.chosenID, store: store)
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Preferred source")
        }
    }

    private var addRow: some View {
        HStack(spacing: 8) {
            TextField("Paste a link", text: $link)
                .textFieldStyle(.roundedBorder)
                .onSubmit(addLink)
                .accessibilityLabel("Link to add")
                .accessibilityIdentifier("sources.add.link")
            Button("Add", action: addLink)
                .disabled(link.trimmingCharacters(in: .whitespaces).isEmpty)
                .accessibilityIdentifier("sources.add.confirm")
        }
        .controlSize(.small)
        .padding(.horizontal, 14)
        .padding(.bottom, 10)
    }

    private var footer: some View {
        HStack(spacing: 8) {
            if store.hasPreference {
                Button("Use Default") { store.choose(nil) }
                    .buttonStyle(.link)
                    .help("Let EP choose: the oldest file that is there, else a radio excerpt")
                    .accessibilityIdentifier("sources.useDefault")
            }
            Spacer(minLength: 0)
            Button("Add source…") { adding.toggle() }
                .accessibilityIdentifier("sources.add")
        }
        .controlSize(.small)
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .overlay(alignment: .top) { HairlineDivider() }
    }

    private func addLink() {
        store.addLink(link)
        link = ""
        adding = false
    }
}

private struct SourceOption: View {
    let source: Components.Schemas.RecordingSourceRead
    let chosen: Bool
    let store: SourcesStore

    private var isLink: Bool { source.role == .link }

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: chosen ? "largecircle.fill.circle" : "circle")
                .font(Typography.glyph)
                .foregroundStyle(chosen ? Palette.accent : Palette.text3)
                .padding(.top, 1)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                TextRow(spacing: 6) {
                    Text(source.title).font(Typography.name)
                    if let chip = source.codecChip {
                        Text(chip)
                            .font(Typography.meta)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Palette.chip, in: RoundedRectangle(cornerRadius: Radius.chip))
                    }
                    Text(source.provenance).font(Typography.secondary).foregroundStyle(Palette.text2)
                    if source.role == .radioExcerpt {
                        Text("excerpt").font(Typography.secondary).foregroundStyle(Palette.warn)
                    }
                    if source.isMissing {
                        Text("file missing").font(Typography.secondary).foregroundStyle(Palette.danger)
                    }
                }
                .lineLimit(1)
                Text(source.location)
                    .font(source.role == .radioExcerpt ? Typography.secondary : Typography.mono)
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 0)
            if isLink, let url = source.source.uri.flatMap(URL.init(string:)) {
                Button("Open") { NSWorkspace.shared.open(url) }
                    .controlSize(.small)
                    .accessibilityLabel("Open link")
                    .accessibilityIdentifier("sources.open.\(source.source.id)")
            }
        }
        .foregroundStyle(isLink ? Palette.text2 : Palette.text)
        .padding(10)
        .background(chosen ? Palette.selSoft : .clear, in: RoundedRectangle(cornerRadius: Radius.largeButton))
        .contentShape(Rectangle())
        .onTapGesture {
            if source.playable, !chosen { store.choose(source.source.id) }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(source.title), \(source.provenance), \(source.location)")
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
        .accessibilityHint(
            isLink ? String(localized: "Links cannot play here") : String(localized: "Plays this source")
        )
        .accessibilityAction(named: "Choose") {
            if source.playable { store.choose(source.source.id) }
        }
        .accessibilityIdentifier("sources.option.\(source.source.id)")
    }
}
