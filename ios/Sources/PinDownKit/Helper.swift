import Combine
import Foundation

public struct Computer: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public var name: String, kind: String
    var key: Data, at: [String]
}

/// Where the paired computers are kept. The app uses the keychain, tests the memory.
public protocol Vault: Sendable {
    func load() -> Data?
    func save(_ data: Data)
}

/// Waits for paired computers to ask, downloads parts of files over Wi-Fi and passes them on.
@MainActor public final class Helper: ObservableObject {
    public enum State: Equatable, Sendable { case searching, ready, helping, forgotten }

    @Published public private(set) var computers: [Computer] = []
    @Published public private(set) var states: [String: State] = [:]
    @Published public private(set) var speed = 0.0              // bytes per second, over the last seconds
    @Published public private(set) var passed: Int64 = 0        // bytes handed to computers since the start
    @Published public private(set) var trouble = ""             // "none", "metered", "low", "off", or "" when all is well
    @Published public var on = true { didSet { look() } }       // the user's switch
    public var name: String { didSet { if name != oldValue { restart() } } }
    public var batteryLow: () -> Bool = { false }
    /// A computer has begun to download something with this device: (title, name of the computer).
    public var begun: (String, String) -> Void = { _, _ in }

    public let id: String
    private let kind: String, vault: Vault, gate = Gate(), run = Crypto.random(8).hex
    private var loops: [String: Task<Void, Never>] = [:], lines: [String: Line] = [:], works: [UUID: (String, Task<Void, Never>)] = [:]
    private let counter = Counter()
    private var clock: Task<Void, Never>?
    private static let silence = 16.0

    private struct Saved: Codable { var id: String, computers: [Computer] }

    public init(name: String, kind: String, vault: Vault) {
        self.name = name
        self.kind = kind
        self.vault = vault
        let saved = vault.load().flatMap { try? JSONDecoder().decode(Saved.self, from: $0) }
        id = saved?.id ?? Crypto.random(8).hex
        computers = saved?.computers ?? []
        if saved == nil { save() }
        gate.changed = { [weak self] in Task { @MainActor in self?.look() } }
        for c in computers { begin(c.id) }
        clock = Task { [weak self] in
            var last: Int64 = 0, samples: [Double] = []
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let self else { return }
                let now = self.counter.value
                samples = (samples + [Double(now - last)]).suffix(3)
                last = now
                let s = samples.reduce(0, +) / Double(samples.count)
                if self.speed != s { self.speed = s }
                if self.passed != now { self.passed = now }
                self.look()
            }
        }
    }

    /// Only for tests with a site on the same computer.
    public nonisolated static func allowLocalLinks() { Internet.localAllowed = true }

    /// Links in the QR code: pindown://pair?k=<secret>&a=<address>,<address>&n=<name>
    public struct Invitation: Equatable, Identifiable, Sendable {
        public let name: String
        let secret: String, at: [String]
        public var id: String { secret }

        public init?(_ url: URL) {
            guard url.scheme?.lowercased() == "pindown", url.host == "pair", let c = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
            let v = { (n: String) in c.queryItems?.first { $0.name == n }?.value ?? "" }
            // Python writes a space as "+".
            name = String(v("n").replacingOccurrences(of: "+", with: " ").prefix(40))
            secret = v("k")
            at = v("a").split(separator: ",").map(String.init).filter { $0.range(of: #"^\d{1,3}(\.\d{1,3}){3}:\d{1,5}$"#, options: .regularExpression) != nil }
            guard (16...64).contains(secret.utf8.count), secret.utf8.allSatisfy({ $0 < 128 }), !at.isEmpty else { return nil }
        }
    }

    /// Pair with the computer whose QR code was scanned. Returns false if it cannot be reached or the code is used up.
    public func pair(_ i: Invitation) async -> Bool {
        let key = PairKey.invitation(i.secret)
        for a in i.at {
            guard let line = try? await Line.dial(a, key) else { continue }
            defer { line.close() }
            do {
                try await line.say(hello(at: ""))
                let there = try await withTimeout(8, or: { line.close() }) { try await line.hear() }
                guard let id = there["id"] as? String, id.range(of: "^[0-9a-f]{16}$", options: .regularExpression) != nil, id != self.id else { return false }
                end(id)
                computers.removeAll { $0.id == id }
                computers.append(Computer(id: id, name: Helper.clean(there["name"], i.name), kind: there["kind"] as? String ?? "windows",
                                          key: key.own.key, at: [a] + i.at.filter { $0 != a }))
                save()
                begin(id)
                return true
            } catch { return false }
        }
        return false
    }

    public func forget(_ id: String) {
        let line = lines.removeValue(forKey: id)            // so that `end` leaves it open for the last word
        computers.removeAll { $0.id == id }
        save()
        Task {
            try? await line?.say(["do": "bye"])
            line?.close()
        }
        end(id)
    }

    /// After a pause, such as the app coming back to the front: try at once.
    public func wake() { for c in computers where lines[c.id] == nil { begin(c.id) } }

    private func restart() { for c in computers { begin(c.id) } }

    // MARK: lines that stay open

    private static func clean(_ v: Any?, _ usual: String) -> String {
        let s = String((v as? String ?? "").unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) }.map(Character.init).prefix(40))
        return s.trimmingCharacters(in: .whitespaces).isEmpty ? usual : s
    }

    private var refusal: String { on ? batteryLow() ? "low" : gate.refusal : "off" }

    private func look() {
        let now = refusal
        guard now != trouble else { return }
        trouble = now
        if !now.isEmpty { for (_, t) in works.values { t.cancel() } }
        for l in lines.values { Task { try? await l.say(["do": "ping", "no": now]) } }
    }

    private func hello(at: String) -> [String: Any] {
        ["do": "hello", "id": id, "name": name, "kind": kind, "run": run, "helps": true, "no": refusal, "at": [String]()]
    }

    private func save() { if let d = try? JSONEncoder().encode(Saved(id: id, computers: computers)) { vault.save(d) } }

    private func end(_ id: String) {
        loops.removeValue(forKey: id)?.cancel()
        lines.removeValue(forKey: id)?.close()
        states[id] = nil
    }

    private func begin(_ id: String) {
        end(id)
        states[id] = .searching
        loops[id] = Task { [weak self] in
            var tries = 0
            while !Task.isCancelled {
                guard let c = await self?.computers.first(where: { $0.id == id }) else { return }
                let began = Date()
                for a in c.at where !Task.isCancelled { await self?.stay(c, a) }
                if Date().timeIntervalSince(began) > 30 { tries = 0 }           // there was a line, so it may be back soon
                if Task.isCancelled { return }
                tries += 1
                if tries % 3 == 1, let a = await Helper.find(c, from: self?.id ?? "") { await self?.stay(c, a) }
                try? await Task.sleep(nanoseconds: UInt64(min(3 * tries, 20)) * 1_000_000_000)
            }
        }
    }

    /// The computer may have another address today.
    private nonisolated static func find(_ c: Computer, from id: String) async -> String? {
        await Task.detached {
            let key = PairKey(c.key), q = key.question(tag: Crypto.tag(id)), a = Crypto.text("PD:2") + key.answer(to: q)
            let ports = Set([47360] + c.at.compactMap { UInt16($0.split(separator: ":").last ?? "") })
            return Networks.ask(q, ports: Array(ports)) { d in
                d.count == 22 && Crypto.same(d.prefix(20).copy, a) ? UInt16(d[20]) << 8 | UInt16(d[21]) : nil
            }
        }.value
    }

    /// Keep a line open for as long as both are there.
    private func stay(_ c: Computer, _ address: String) async {
        let key = PairKey(c.key)
        let line: Line
        do { line = try await Line.dial(address, key) } catch {
            if error is Line.Forgotten, states[c.id] != nil { states[c.id] = .forgotten }
            return
        }
        defer { line.close() }
        if Task.isCancelled { return }
        do {
            try await line.say(hello(at: address))
            let there = try await withTimeout(8, or: { line.close() }) { try await line.hear() }
            guard !Task.isCancelled, let i = computers.firstIndex(where: { $0.id == c.id }), there["do"] as? String == "hello" else { return }
            var new = computers[i]
            new.name = Helper.clean(there["name"], new.name)
            let more = (there["at"] as? [String] ?? []).filter { $0.contains(":") }
            new.at = Array(([address] + more.filter { $0 != address }).prefix(5))
            if new != computers[i] { computers[i] = new; save() }
            lines[c.id] = line
            states[c.id] = .ready
            defer { if lines[c.id] === line { lines[c.id] = nil; if states[c.id] != nil { states[c.id] = .searching } } }
            let ping = Task { [weak self] in
                while !Task.isCancelled {
                    try await Task.sleep(nanoseconds: 5_000_000_000)
                    if line.silence > Helper.silence { line.close(); return }
                    try await line.say(["do": "ping", "no": self?.refusal ?? "off"])
                }
            }
            defer { ping.cancel() }
            while !Task.isCancelled {
                let what = try await line.hear()
                switch what["do"] as? String {
                case "fetch": work(new.id, address, key, what)
                case "begin": begun(Helper.clean(what["title"], "PinDown"), new.name)
                case "bye":
                    computers.removeAll { $0.id == c.id }
                    save()
                    states[c.id] = nil
                    loops[c.id] = nil
                    return
                default: break
                }
            }
        } catch { /* gone; the loop tries again */ }
    }

    private func work(_ computer: String, _ address: String, _ key: PairKey, _ ask: [String: Any]) {
        guard works.count < 32, let n = ask["n"] as? NSNumber else { return }
        let mark = UUID(), counter = counter
        let t = Task { [weak self] in
            if let line = try? await Line.dial(address, key) {
                try? await line.say(["do": "data", "n": n])
                let no = await self?.refusal ?? "off"
                if no.isEmpty { await Fetch.run(ask, line) { counter.add($0) } } else { try? await line.say(["no": no]) }
                line.close()
            }
            self?.ended(mark, computer)
        }
        works[mark] = (computer, t)
        states[computer] = .helping
    }

    private func ended(_ mark: UUID, _ computer: String) {
        works[mark] = nil
        if states[computer] == .helping && !works.values.contains(where: { $0.0 == computer }) { states[computer] = .ready }
    }
}

extension Crypto {
    static func tag(_ id: String) -> Data { sha(text(id)).prefix(4).copy }
}

final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var n: Int64 = 0
    var value: Int64 { lock.withLock { n } }
    func add(_ k: Int) { lock.withLock { n += Int64(k) } }
}
