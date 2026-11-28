import Foundation

/// Where a store's load of what a column or panel shows is: nothing to load, on its way,
/// loaded, or failed with the message the view shows (with Retry). A reload keeps what is
/// shown, so a store may leave `.loaded` in place while it asks again.
enum LoadPhase: Equatable {
    case idle, loading, loaded
    case failed(String)
}

/// Where a sheet that loads what it works on once, as it opens, is (the edit sheets, the
/// import review): loading, ready to work with, or failed with the message it shows. Not
/// `LoadPhase`: a sheet always has something to load, and it awaits that one load in its
/// `.task` instead of running loads of its own that replace each other.
enum SheetPhase: Equatable {
    case loading, ready
    case failed(String)
}

extension ServerConnection {
    /// Runs a store's load in `task`, cancelling the load before it.
    ///
    /// `work` loads and applies what it got; it checks `Task.isCancelled` (and whatever
    /// else says the answer is stale) before applying. A failure is dropped when it is a
    /// cancellation, when the task was cancelled meanwhile, or when `isCurrent` says the
    /// load is stale (a generation moved on); otherwise `failed` shows it and
    /// `reportFailure(_:)` decides whether the server is unreachable.
    func load(
        _ task: inout Task<Void, Never>?,
        isCurrent: @escaping () -> Bool = { true },
        _ work: @escaping () async throws -> Void,
        failed: @escaping (any Error) -> Void = { _ in }
    ) {
        task?.cancel()
        task = Task {
            do {
                try await work()
            } catch {
                guard !Task.isCancelled, isCurrent(), !Self.isCancellation(error) else { return }
                failed(error)
                reportFailure(error)
            }
        }
    }
}
