import CryptoKit
import Foundation

/// Everything two paired devices compute. app/peers.py does the same; Tests/vectors.json holds examples of both.
enum Crypto {
    static func mac(_ key: Data, _ parts: Data...) -> Data {
        var m = HMAC<SHA256>(key: SymmetricKey(data: key))
        for p in parts { m.update(data: p) }
        return Data(m.finalize())
    }

    static func cipher(_ key: Data, _ number: UInt64, _ data: Data) -> Data {
        var out = Data(capacity: data.count), block: UInt64 = 0
        var rest = data[...]
        while !rest.isEmpty {
            let pad = mac(key, bytes(number), bytes(block))
            out.append(contentsOf: zip(rest.prefix(32), pad).map { $0 ^ $1 })
            rest = rest.dropFirst(32)
            block += 1
        }
        return out
    }

    static func sha(_ d: Data) -> Data { Data(SHA256.hash(data: d)) }
    static func bytes(_ n: UInt64) -> Data { withUnsafeBytes(of: n.bigEndian) { Data($0) } }
    static func bytes(_ n: UInt32) -> Data { withUnsafeBytes(of: n.bigEndian) { Data($0) } }
    static func text(_ s: String) -> Data { Data(s.utf8) }
    static func random(_ n: Int) -> Data { Data((0..<n).map { _ in UInt8.random(in: 0...255) }) }     // the system's secure source

    /// Takes the same time wherever the difference is.
    static func same(_ a: Data, _ b: Data) -> Bool {
        a.count == b.count && zip(a, b).reduce(UInt8(0)) { $0 | ($1.0 ^ $1.1) } == 0
    }
}

struct PairKey {
    let key: Data, id: Data

    init(_ key: Data) {
        self.key = key
        id = Data(Crypto.mac(key, Crypto.text("id")).prefix(8))
    }

    /// The key behind a QR code; it is good for one pairing.
    static func invitation(_ secret: String) -> PairKey { PairKey(Data(SHA256.hash(data: Crypto.text("PinDown qr " + secret)))) }

    /// The key that both keep after that pairing.
    var own: PairKey { PairKey(Crypto.mac(key, Crypto.text("pair"))) }

    func hello(_ nonce: Data = Crypto.random(16)) -> Data { Crypto.text("PND2") + id + nonce }
    func here(_ hello: Data, _ nonce: Data) -> Data { Crypto.mac(Crypto.mac(key, hello, nonce), Crypto.text("here")).prefix(16).copy }

    /// "Are you there?" for the network. `tag` tells the computer that it did not ask itself.
    func question(tag: Data, nonce: Data = Crypto.random(16)) -> Data {
        let q = Crypto.text("PD?2") + id + tag + nonce
        return q + Crypto.mac(key, q).prefix(16)
    }
    func answer(to question: Data) -> Data { Crypto.mac(key, Crypto.text("here"), question).prefix(16).copy }
}

extension Data {
    /// Starts at index 0 again, which a part of another Data does not.
    var copy: Data { Data(self) }

    init?(hex: String) {
        guard hex.count % 2 == 0 else { return nil }
        self.init()
        var i = hex.startIndex
        while i < hex.endIndex {
            let j = hex.index(i, offsetBy: 2)
            guard let b = UInt8(hex[i..<j], radix: 16) else { return nil }
            append(b)
            i = j
        }
    }
    var hex: String { map { String(format: "%02x", $0) }.joined() }
}

enum Kind: UInt8 { case message = 0x4A, data = 0x44, end = 0x45 }       // J, D, E

struct LineError: Error { let what: String; init(_ what: String) { self.what = what } }

/// One direction of a connection: seals what leaves, or opens what comes.
struct Seal {
    let key: Data, check: Data
    private(set) var number: UInt64 = 0

    init(base: Data, _ word: String) {
        key = Crypto.mac(base, Crypto.text(word))
        check = Crypto.mac(base, Crypto.text(word + " check"))
    }

    mutating func close(_ kind: Kind, _ body: Data) -> Data {
        let body = kind == .message ? Crypto.cipher(key, number, body) : body
        let head = Data([kind.rawValue]) + Crypto.bytes(UInt32(body.count))
        let tag = Crypto.mac(check, Crypto.bytes(number), head, body).prefix(16)
        number += 1
        return head + body + tag
    }

    static func length(_ head: Data) throws -> Int {
        guard head.count == 5 else { throw LineError("closed") }
        let n = head.dropFirst().reduce(0) { $0 << 8 | Int($1) }
        guard n <= 1 << 20 else { throw LineError("bad message") }
        return n
    }

    mutating func open(_ head: Data, _ rest: Data) throws -> (Kind, Data) {
        let body = rest.prefix(rest.count - 16).copy
        guard let kind = Kind(rawValue: head.first ?? 0),
              Crypto.same(Crypto.mac(check, Crypto.bytes(number), head, body).prefix(16).copy, rest.suffix(16).copy) else { throw LineError("bad check") }
        defer { number += 1 }
        return (kind, kind == .message ? Crypto.cipher(key, number, body) : body)
    }
}
