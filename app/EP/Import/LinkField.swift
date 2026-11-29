import AppKit
import EPAPI
import SwiftUI

/// The link field: 40 pt, radius 8, 2 pt `--sel` border while focused, 14 pt text, with
/// the detected-kind pill inside on the right.
struct LinkField: View {
    let draft: ImportDraft
    var focused: FocusState<Bool>.Binding
    let submit: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            TextField(
                "Link or folder", text: Binding(get: { draft.text }, set: { draft.update($0) }),
                prompt: Text("https://…")
            )
            .textFieldStyle(.plain)
            .font(.system(size: 14))
            .focused(focused)
            .onSubmit(submit)
            .accessibilityLabel("Link to import")
            .accessibilityIdentifier("import.link")
            if draft.detected == .checking {
                ProgressView().controlSize(.small)
            } else if let pill = draft.pill {
                Text(pill)
                    .font(Typography.secondary)
                    .foregroundStyle(isImportable ? Palette.text : Palette.text2)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 2)
                    .background(isImportable ? Palette.selSoft : Palette.chip, in: Capsule())
                    .accessibilityIdentifier("import.kind")
            }
        }
        .padding(.horizontal, 12)
        .frame(height: Metrics.largeButtonHeight)
        .background(Palette.field, in: RoundedRectangle(cornerRadius: Radius.largeButton))
        .overlay(
            RoundedRectangle(cornerRadius: Radius.largeButton)
                .strokeBorder(
                    focused.wrappedValue ? Palette.sel : Palette.line,
                    lineWidth: focused.wrappedValue ? 2 : Metrics.hairline)
        )
        .accessibilityElement(children: .contain)
    }

    private var isImportable: Bool {
        switch draft.detected {
        case .link, .folder: true
        default: false
        }
    }
}
