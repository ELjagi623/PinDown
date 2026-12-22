import Foundation
import Network

/// A connection to a computer on which both sides have proven that they know the key of the pair.
final class Line: @unchecked Sendable {
    struct Forgotten: Error {}

    private let connection: NWConnection
    private let lock = NSLock()
    private var outgoing: Seal, incoming: Seal
    private var heard = Date()
    private static let queue = DispatchQueue(label: "app.pindown.line", attributes: .concurrent)

    private init(_ connection: NWConnection, base: Data) {
        self.connection = connection
        outgoing = Seal(base: base, "up")
        incoming = Seal(base: base, "down")
    }

    /// Never over mobile data, not even to the computer.
    private static var parameters: NWParameters {
        let tcp = NWProtocolTCP.Options()
        tcp.noDelay = true
        tcp.connectionTimeout = 5
        let p = NWParameters(tls: nil, tcp: tcp)
        p.prohibitedInterfaceTypes = [.cellular]
        p.prohibitExpensivePaths = true
        p.preferNoProxies = true
        return p
    }

    static func dial(_ address: String, _ key: PairKey) async throws -> Line {
        let parts = address.split(separator: ":")
        guard parts.count == 2, let port = NWEndpoint.Port(String(parts[1])) else { throw LineError("address") }
        let c = NWConnection(host: NWEndpoint.Host(String(parts[0])), port: port, using: parameters)
        do {
            try await start(c)
            let hello = key.hello()
            try await send(c, hello)
            let answer = try await withTimeout(8, or: { c.cancel() }) { try await receive(c, 32) }
            if answer == Data(count: 32) { throw Forgotten() }
            let nonce = answer.prefix(16).copy
            guard Crypto.same(answer.suffix(16).copy, key.here(hello, nonce)) else { throw LineError("not the same computer") }
            return Line(c, base: Crypto.mac(key.key, hello, nonce))
        } catch {
            c.cancel()
            throw error
        }
    }

    private static func start(_ c: NWConnection) async throws {
        let once = Once()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (go: CheckedContinuation<Void, Error>) in
                c.stateUpdateHandler = { state in
                    switch state {
                    case .ready: once.run { go.resume() }
                    case .waiting(let e), .failed(let e): once.run { go.resume(throwing: e) }     // waiting: nobody answers there now
                    case .cancelled: once.run { go.resume(throwing: LineError("closed")) }
                    default: break
                    }
                }
                c.start(queue: queue)
                queue.asyncAfter(deadline: .now() + 6) { once.run { go.resume(throwing: LineError("too slow")) } }
            }
        } onCancel: { c.cancel() }
    }

    private static func send(_ c: NWConnection, _ data: Data) async throws {
        try await withCheckedThrowingContinuation { (go: CheckedContinuation<Void, Error>) in
            c.send(content: data, completion: .contentProcessed { e in if let e { go.resume(throwing: e) } else { go.resume() } })
        }
    }

    private static func receive(_ c: NWConnection, _ n: Int) async throws -> Data {
        try await withCheckedThrowingContinuation { go in
            c.receive(minimumIncompleteLength: n, maximumLength: n) { data, _, _, e in
                if let data, data.count == n { go.resume(returning: data) } else { go.resume(throwing: e ?? LineError("closed")) }
            }
        }
    }

    /// Puts it in line at once; `done` is called when the system has taken it.
    func post(_ kind: Kind, _ body: Data = Data(), done: @escaping @Sendable (Error?) -> Void) {
        lock.lock()
        connection.send(content: outgoing.close(kind, body), completion: .contentProcessed { done($0) })
        lock.unlock()
    }

    func send(_ kind: Kind, _ body: Data = Data()) async throws {
        try await withCheckedThrowingContinuation { (go: CheckedContinuation<Void, Error>) in
            post(kind, body) { e in if let e { go.resume(throwing: e) } else { go.resume() } }
        }
    }

    func say(_ what: [String: Any]) async throws { try await send(.message, JSONSerialization.data(withJSONObject: what)) }

    /// The next message. Only one caller at a time.
    func hear() async throws -> [String: Any] {
        let head = try await Line.receive(connection, 5)
        let rest = try await Line.receive(connection, try Seal.length(head) + 16)
        let (kind, body) = try incoming.open(head, rest)
        lock.withLock { heard = Date() }
        guard kind == .message, let what = try JSONSerialization.jsonObject(with: body) as? [String: Any] else { throw LineError("bad message") }
        return what
    }

    /// Seconds since the computer last said something.
    var silence: TimeInterval { lock.withLock { Date().timeIntervalSince(heard) } }

    /// Calls `gone` when the computer hangs up. For connections on which it says nothing more.
    func watch(_ gone: @escaping @Sendable () -> Void) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 1) { _, _, _, _ in gone() }
    }

    func close() { connection.cancel() }
}

/// Lets only the first of several events through.
final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var done = false
    func run(_ f: () -> Void) {
        let first = lock.withLock { () -> Bool in defer { done = true }; return !done }
        if first { f() }
    }
}

/// `or` must make `work` end.
func withTimeout<T: Sendable>(_ seconds: Double, or stop: @escaping @Sendable () -> Void, _ work: () async throws -> T) async throws -> T {
    let clock = Task {
        try await Task.sleep(nanoseconds: UInt64(seconds * 1e9))
        stop()
    }
    defer { clock.cancel() }
    return try await work()
}
