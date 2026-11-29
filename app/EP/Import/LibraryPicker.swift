import AppKit
import EPAPI
import SwiftUI

/// "Search the library for another…" (/): a library search (`SearchStore`) for the row
/// type the issue may be answered with; the hit chosen becomes the pick.
struct LibraryPicker: View {
    let type: Components.Schemas.EntityType
    let model: ReviewModel
    let close: () -> Void

    @Environment(ServerConnection.self) private var connection
    @State private var search: SearchStore?
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            TextField(
                "Search the library",
                text: Binding(get: { search?.query ?? "" }, set: { search?.update($0) })
            )
            .textFieldStyle(.roundedBorder)
            .focused($focused)
            .onKeyPress(.downArrow) {
                search?.move(1); return .handled
            }
            .onKeyPress(.upArrow) {
                search?.move(-1); return .handled
            }
            .onKeyPress(.escape) {
                close(); return .handled
            }
            .onSubmit { if let hit = search?.selected { choose(hit) } }
            .accessibilityIdentifier("review.search.field")
            if let search {
                ForEach(Array(search.hits.prefix(6).enumerated()), id: \.element.id) { index, hit in
                    Button {
                        choose(hit)
                    } label: {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(hit.title).font(Typography.name)
                            Text(hit.detail).font(Typography.secondary).foregroundStyle(Palette.text2)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(
                            index == search.selection ? Palette.selSoft : .clear,
                            in: RoundedRectangle(cornerRadius: Radius.row)
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityIdentifier("review.search.row.\(index)")
                }
            }
        }
        .onAppear {
            if search == nil { search = SearchStore(connection: connection, types: [type], grouped: false) }
            focused = true
        }
    }

    private func choose(_ hit: EntitySummary) {
        model.addCandidate(id: hit.ref.id, title: hit.title, detail: hit.detail)
        close()
    }
}
