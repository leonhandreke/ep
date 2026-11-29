import EPAPI
import SwiftUI

/// TAGS · n: chips (#name, count, remove) and the "+ Add tag" field with suggestions.
struct TagsSection: View {
    let details: EntityDetails
    let id: String

    @Environment(WindowModel.self) private var window: WindowModel?

    var body: some View {
        DetailSection(title: String(localized: "Tags · \(details.tags.count)"), id: "\(id).tags") {
            FlowLayout(spacing: 6) {
                ForEach(details.tags, id: \.id) { tag in
                    TagChip(tag: tag, id: "\(id).tag.\(tag.id)", show: window?.showTag) { details.removeTag(tag) }
                }
                AddTagField(details: details, id: "\(id).addTag")
            }
            if let error = details.tagError {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
            }
        }
    }
}

private struct TagChip: View {
    let tag: Components.Schemas.TagRead
    let id: String
    let show: ((Components.Schemas.TagRead) -> Void)?
    let remove: () -> Void

    var body: some View {
        TextRow(spacing: 4) {
            Button {
                show?(tag)
            } label: {
                Text(verbatim: "#\(tag.name)")
                    .font(Typography.body)
                    .foregroundStyle(Palette.text)
            }
            .buttonStyle(.plain)
            .pointerStyle(.link)
            .help("Show everything tagged \(tag.name)")
            .accessibilityLabel("Tag \(tag.name), \(tag.count) items")
            .accessibilityHint("Shows everything tagged \(tag.name)")
            .accessibilityIdentifier(id)
            Text(Format.count(tag.count))
                .font(Typography.meta)
                .foregroundStyle(Palette.text3)
                .monospacedDigit()
                .accessibilityHidden(true)
            Button(action: remove) {
                Image(systemName: "xmark")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(Palette.text3)
                    .frame(width: 18, height: 18)
                    .contentShape(Circle())
            }
            .buttonStyle(RemoveTagButtonStyle())
            .centeredOnText()
            .accessibilityLabel("Remove tag \(tag.name)")
            .accessibilityIdentifier("\(id).remove")
        }
        .padding(.leading, 10)
        .padding(.trailing, 4)
        .frame(height: RowHeight.tagChip)
        .background(Palette.chip, in: Capsule())
    }
}

private struct RemoveTagButtonStyle: ButtonStyle {
    @State private var hovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .background(Circle().fill(hovering || configuration.isPressed ? Palette.line : .clear))
            .onHover { hovering = $0 }
    }
}

/// The dashed "+ Add tag" pill; typing shows suggestions below it.
private struct AddTagField: View {
    let details: EntityDetails
    let id: String

    @Environment(ServerConnection.self) private var connection
    @Environment(CoverImages.self) private var covers
    @State private var text = ""
    @State private var suggestions: TagSuggestions?
    @State private var popup = FloatingPopup()
    @State private var anchor: NSView?
    @FocusState private var focused: Bool

    var body: some View {
        TextField("", text: $text, prompt: Text("+ Add tag").foregroundStyle(Palette.text3))
            .textFieldStyle(.plain)
            .font(Typography.body)
            .focused($focused)
            .frame(width: text.isEmpty ? 70 : 140)
            .padding(.horizontal, 10)
            .frame(height: RowHeight.tagChip)
            .overlay(
                Capsule().strokeBorder(Palette.text3, style: StrokeStyle(lineWidth: 1, dash: [3, 2]))
            )
            .background(PopupAnchor { anchor = $0 })
            .onSubmit(add)
            .onKeyPress(.downArrow) {
                suggestions?.move(1)
                return .handled
            }
            .onKeyPress(.upArrow) {
                suggestions?.move(-1)
                return .handled
            }
            .onKeyPress(.escape) {
                text = ""
                return .handled
            }
            .onChange(of: text) { _, new in
                let model = suggestions ?? TagSuggestions(connection: connection)
                suggestions = model
                model.update(new, existing: details.tags)
            }
            .onChange(of: focused) { _, isFocused in
                if !isFocused { text = "" }
            }
            .onChange(of: popupState) { _, _ in updatePopup() }
            .onDisappear { popup.hide() }
            .accessibilityLabel("Add tag")
            .accessibilityIdentifier(id)
    }

    /// What the popup depends on, to show, move or hide it.
    private var popupState: [String] {
        guard focused, let suggestions, suggestions.isOpen else { return [] }
        return suggestions.rows.map(\.name) + ["\(suggestions.selection)"]
    }

    private func updatePopup() {
        guard focused, let suggestions, suggestions.isOpen, let anchor, let window = anchor.window,
            let frame = anchor.screenFrame
        else { return popup.hide() }
        let size = CGSize(width: 240, height: CGFloat(suggestions.rows.count) * RowHeight.tagSuggestion + 30)
        popup.show(
            TagSuggestionList(model: suggestions, id: "\(id).suggestions") { name in add(name) }
                .environment(connection).environment(covers),
            size: size, below: frame, in: window)
    }

    private func add() {
        guard let name = suggestions?.chosenName else { return }
        add(name)
    }

    private func add(_ name: String) {
        details.addTag(name)
        text = ""
        suggestions?.clear()
        popup.hide()
    }
}

/// The suggestion popover (width 240, radius 8, padding 4): "Typing “str”", existing
/// tags with counts, then "Create “#str”".
private struct TagSuggestionList: View {
    let model: TagSuggestions
    let id: String
    let choose: (String) -> Void

    var body: some View {
        PopupCard(radius: Radius.largeButton) {
            VStack(alignment: .leading, spacing: 0) {
                Text("Typing “\(model.trimmed)”")
                    .font(Typography.meta)
                    .foregroundStyle(Palette.text3)
                    .padding(.horizontal, 8)
                    .frame(height: 22, alignment: .leading)
                ForEach(Array(model.rows.enumerated()), id: \.offset) { index, row in
                    let selected = index == model.selection
                    TextRow {
                        switch row {
                        case .existing(let tag):
                            Text(verbatim: "#\(tag.name)").lineLimit(1)
                            Spacer(minLength: 8)
                            Text(Format.count(tag.count))
                                .font(Typography.meta)
                                .monospacedDigit()
                                .foregroundStyle(selected ? Palette.selText : Palette.text3)
                        case .create(let name):
                            Text("Create “#\(name)”")
                                .lineLimit(1)
                                .foregroundStyle(selected ? Palette.selText : Palette.text2)
                            Spacer(minLength: 0)
                        }
                    }
                    .font(Typography.body)
                    .foregroundStyle(selected ? Palette.selText : Palette.text)
                    .padding(.horizontal, 8)
                    .frame(height: RowHeight.tagSuggestion)
                    .background(selected ? Palette.sel : .clear, in: RoundedRectangle(cornerRadius: Radius.row))
                    .contentShape(Rectangle())
                    .onTapGesture { choose(row.name) }
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
                    .accessibilityIdentifier("\(id).row.\(index)")
                }
            }
            .padding(4)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Tag suggestions")
        .accessibilityIdentifier(id)
    }
}
