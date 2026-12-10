import EPAPI
import SwiftUI

/// Settings: one pane. Server address with its connection status, the server's
/// version and library counts (`GET /api/server`), whether this Mac is the server's proxy for
/// Bandcamp and YouTube (`RelayClient`), and the server's repositories (read-only, set in
/// the server's settings), each with Scan.
struct SettingsView: View {
    @Environment(AppSettings.self) private var settings
    @Environment(ServerConnection.self) private var connection
    @Environment(Repositories.self) private var repositories
    @Environment(RelayClient.self) private var relay
    @State private var address = ""
    @State private var isInvalid = false

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 14, verticalSpacing: 14) {
                GridRow {
                    label("Server")
                    server
                }
                GridRow {
                    label("Proxy")
                    proxy
                }
            }
            repositoryList
        }
        .font(Typography.body)
        .padding(24)
        .frame(width: 720, alignment: .topLeading)
        .frame(minHeight: 480, alignment: .top)
        .onAppear { address = settings.serverURL.absoluteString }
        // The repositories are the server's: load them whenever the server (again) answers.
        .task(id: connection.isConnected) {
            if connection.isConnected { await repositories.load() }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("settings.window")
    }

    private func label(_ text: LocalizedStringKey) -> some View {
        Text(text)
            .foregroundStyle(Palette.text2)
            .frame(width: 150, alignment: .trailing)
            .gridColumnAlignment(.trailing)
    }

    // MARK: - Server

    private var server: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                TextField("Server", text: $address, prompt: Text(AppSettings.defaultServerURL.absoluteString))
                    .font(Typography.mono)
                    .labelsHidden()
                    .frame(width: 280)
                    .disabled(settings.isServerURLOverridden)
                    .onSubmit(apply)
                    .accessibilityLabel("Server address")
                    .accessibilityIdentifier("settings.serverURL")
                ConnectionBadge()
                Button(connection.isConnected ? "Test" : "Retry", action: test)
                    .controlSize(.small)
                    .disabled(connection.state.isConnecting)
                    .help("Connect to this address now")
                    .accessibilityLabel("Test connection")
                    .accessibilityIdentifier("settings.retry")
            }
            if isInvalid {
                Text("Enter an address like http://localhost:8000.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .accessibilityIdentifier("settings.invalid")
            } else if settings.isServerURLOverridden {
                Text("Set for this run by EP_SERVER_URL or -serverURL.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
            }
            switch connection.state {
            case .connected(let server):
                Text(
                    "Server \(server.version) · \(Format.count(server.counts.artists)) artists · \(Format.count(server.counts.tracks)) tracks"
                )
                .font(Typography.secondary)
                .foregroundStyle(Palette.text2)
                .accessibilityIdentifier("settings.serverInfo")
            case .unreachable(let message):
                Text(message)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text3)
                    .lineLimit(2)
                    .accessibilityIdentifier("settings.serverError")
            case .connecting:
                EmptyView()
            }
        }
    }

    /// Whether the server sends its Bandcamp and YouTube requests through this Mac.
    private var proxy: some View {
        let (text, color): (String, Color) =
            switch relay.state {
            case .off:
                (String(localized: "Not used: the server's relay is off"), Palette.text3)
            case .connecting:
                (String(localized: "Connecting…"), Palette.text3)
            case .connected:
                (
                    String(
                        localized:
                            "Bandcamp and YouTube imports use this Mac's connection · \(Format.count(relay.relayed)) connections"
                    ), Palette.text2
                )
            case .reconnecting(let message):
                (String(localized: "Reconnecting · \(message)"), Palette.text3)
            }
        return Text(text)
            .font(Typography.secondary)
            .foregroundStyle(color)
            .lineLimit(2)
            .accessibilityIdentifier("settings.proxy")
    }

    /// Return in the field, or Test / Retry: a changed address is saved and used; the same
    /// address is tried again.
    private func test() {
        if settings.isServerURLOverridden || AppSettings.parseServerURL(address) == settings.serverURL {
            Task { await connection.connect() }
        } else {
            apply()
        }
    }

    private func apply() {
        guard let url = AppSettings.parseServerURL(address) else {
            isInvalid = true
            return
        }
        isInvalid = false
        address = url.absoluteString
        settings.serverURL = url
        Task { await connection.use(serverURL: url) }
    }

    // MARK: - Repositories

    private var repositoryList: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Repositories").font(Typography.name)
                Text("Where the server keeps music, set in its settings.")
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.text2)
            }
            VStack(spacing: 0) {
                if !connection.isConnected && !repositories.isLoaded {
                    repositoryMessage("Repositories show once the server answers.")
                } else if repositories.isLoaded && repositories.repositories.isEmpty {
                    repositoryMessage("The server has no repositories.")
                } else {
                    ForEach(Array(repositories.repositories.enumerated()), id: \.element.name) { index, repository in
                        if index > 0 { HairlineDivider() }
                        RepositoryRow(repository: repository, connected: connection.isConnected)
                    }
                }
            }
            .overlay(RoundedRectangle(cornerRadius: Radius.largeButton).strokeBorder(Palette.line))
            .clipShape(RoundedRectangle(cornerRadius: Radius.largeButton))
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Repositories")
            .accessibilityIdentifier("settings.repositories")
            Text("Scan imports the album folders in a repository that are not imported yet.")
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
            if let error = repositories.error {
                Text(error)
                    .font(Typography.secondary)
                    .foregroundStyle(Palette.danger)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("settings.repositories.error")
            }
        }
    }

    private func repositoryMessage(_ text: LocalizedStringKey) -> some View {
        Text(text)
            .font(Typography.secondary)
            .foregroundStyle(Palette.text3)
            .frame(maxWidth: .infinity, minHeight: RowHeight.repository * 3)
            .accessibilityIdentifier("settings.repositories.message")
    }
}

/// A repository: its name (mono), managed / watched since, its status ("importing",
/// "last import 21:02", "idle", or what the last scan did) and Scan.
private struct RepositoryRow: View {
    let repository: Components.Schemas.RepositoryRead
    let connected: Bool

    @Environment(Repositories.self) private var repositories

    var body: some View {
        TextRow(spacing: 10) {
            Text(repository.name)
                .font(Typography.mono)
                .foregroundStyle(Palette.text)
                .lineLimit(1)
                .help(repository.uri)
            Text(repository.roleText)
                .font(Typography.secondary)
                .foregroundStyle(Palette.text2)
                .lineLimit(1)
                .accessibilityIdentifier("settings.repository.\(repository.name).role")
            Spacer(minLength: 8)
            Text(repositories.scanResults[repository.name] ?? repository.statusText())
                .font(Typography.secondary)
                .foregroundStyle(Palette.text3)
                .monospacedDigit()
                .lineLimit(1)
                .accessibilityIdentifier("settings.repository.\(repository.name).status")
            Button("Scan") { Task { await repositories.scan(repository.name) } }
                .controlSize(.small)
                .disabled(!connected || repositories.scanning != nil)
                .help("Import the album folders in “\(repository.name)” that are not imported yet")
                .accessibilityLabel("Scan \(repository.name)")
                .accessibilityIdentifier("settings.repository.\(repository.name).scan")
        }
        .padding(.horizontal, 10)
        .frame(minHeight: RowHeight.repository)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(repository.name)
        .accessibilityIdentifier("settings.repository.\(repository.name)")
    }
}

/// "● Connected" (`--ok`), "● Not reachable" (`--danger`) or "Connecting…".
private struct ConnectionBadge: View {
    @Environment(ServerConnection.self) private var connection

    var body: some View {
        HStack(spacing: 6) {
            switch connection.state {
            case .connecting:
                ProgressView().controlSize(.mini)
                Text("Connecting…").foregroundStyle(Palette.text3)
            case .connected:
                Circle().fill(Palette.ok).frame(width: 8, height: 8)
                Text("Connected").foregroundStyle(Palette.ok)
            case .unreachable:
                Circle().fill(Palette.danger).frame(width: 8, height: 8)
                Text("Not reachable").foregroundStyle(Palette.danger)
            }
        }
        .font(Typography.secondary)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("settings.connectionStatus")
    }
}
