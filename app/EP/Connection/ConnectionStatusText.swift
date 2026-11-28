import EPAPI
import SwiftUI

/// What the connection is doing, in the artists column until it has artists to show.
struct ConnectionStatusText: View {
    @Environment(ServerConnection.self) private var connection

    var body: some View {
        Group {
            switch connection.state {
            case .connecting:
                Text("Connecting to \(connection.serverURL.hostAndPort)…")
            case .connected(let server):
                Text("Connected to \(connection.serverURL.hostAndPort) · EP \(server.version)")
            case .unreachable:
                Text("Not connected")
            }
        }
        .font(Typography.secondary)
        .foregroundStyle(Palette.text3)
        .multilineTextAlignment(.center)
        .padding()
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .accessibilityIdentifier("connection.status")
    }
}
