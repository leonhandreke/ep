import SwiftUI

/// A centred message in an empty or failed column, with an optional Retry.
struct ColumnMessage: View {
    let id: String
    let text: String
    var retry: (() -> Void)?

    var body: some View {
        VStack(spacing: 8) {
            Text(text)
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .multilineTextAlignment(.center)
            if let retry {
                Button("Retry", action: retry)
                    .controlSize(.small)
                    .accessibilityIdentifier("\(id).retry")
            }
        }
        .padding()
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("\(id).message")
    }
}
