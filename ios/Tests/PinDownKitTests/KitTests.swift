import XCTest
@testable import PinDownKit

final class KitTests: XCTestCase {
    /// The numbers come from the Python side: python tests/test_peers.py --vectors
    func testTheSameAsTheComputer() throws {
        let url = try XCTUnwrap(Bundle.module.url(forResource: "vectors", withExtension: "json"))
        let v = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: String])
        let hex = { (k: String) in Data(hex: v[k]!)! }
        let invite = PairKey.invitation(v["secret"]!), own = invite.own
        XCTAssertEqual([invite.key, invite.id, own.key, own.id], [hex("invite_key"), hex("invite_id"), hex("key"), hex("id")])
        let nonce = Data(0..<16)
        XCTAssertEqual(own.hello(nonce), hex("hello"))
        XCTAssertEqual(own.here(hex("hello"), hex("nonce")), hex("here"))
        XCTAssertEqual(own.question(tag: Crypto.text("abcd"), nonce: nonce), hex("question") + hex("question_check"))
        XCTAssertEqual(own.answer(to: hex("question") + hex("question_check")), hex("answer"))

        let base = Crypto.mac(own.key, hex("hello"), hex("nonce"))
        var up = Seal(base: base, "up"), down = Seal(base: base, "down"), mine = Seal(base: base, "up")
        let (kind, first) = try read(&up, hex("up"), 0)
        XCTAssertEqual(kind, .message)
        XCTAssertEqual(try JSONSerialization.jsonObject(with: first) as? [String: String], ["do": "ping", "no": ""])
        XCTAssertEqual(mine.close(.message, first) + mine.close(.data, Data("0123456789".utf8)) + mine.close(.end, Data()), hex("up"))
        let fetch = try XCTUnwrap(JSONSerialization.jsonObject(with: read(&down, hex("down"), 0).1) as? [String: Any])
        XCTAssertEqual(fetch["url"] as? String, "https://example.com/ä?x=1")
        XCTAssertEqual(fetch["n"] as? Int, 7)
    }

    private func read(_ s: inout Seal, _ all: Data, _ at: Int) throws -> (Kind, Data) {
        let head = all.dropFirst(at).prefix(5).copy, n = try Seal.length(head)
        return try s.open(head, all.dropFirst(at + 5).prefix(n + 16).copy)
    }

    func testChangedDataIsRefused() throws {
        let base = Crypto.random(32)
        var a = Seal(base: base, "up"), b = Seal(base: base, "up")
        var sealed = a.close(.data, Crypto.random(1000))
        sealed[500] ^= 1
        XCTAssertThrowsError(try b.open(sealed.prefix(5).copy, sealed.dropFirst(5).copy))
        XCTAssertThrowsError(try Seal.length(Data([0x44, 0xFF, 0, 0, 0])))
    }

    func testInvitations() {
        let i = Helper.Invitation(URL(string: "pindown://pair?k=AbCdEf0123456789-_xyzXYZ&a=192.168.1.5:47360,10.0.0.2:47361&n=My+PC")!)
        XCTAssertEqual(i?.name, "My PC")
        XCTAssertEqual(i?.at, ["192.168.1.5:47360", "10.0.0.2:47361"])
        for bad in ["https://pair?k=AbCdEf0123456789-_xyzXYZ&a=192.168.1.5:1", "pindown://pair?k=short&a=192.168.1.5:1", "pindown://pair?k=AbCdEf0123456789-_xyzXYZ&a=evil.com:1", "pindown://other"] {
            XCTAssertNil(Helper.Invitation(URL(string: bad)!), bad)
        }
    }

    func testOnlyTheInternet() {
        for bad in ["http://192.168.1.1/", "http://10.1.2.3/", "http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://[fe80::1]/", "http://169.254.169.254/", "http://[::ffff:192.168.1.1]/", "ftp://1.1.1.1/", "file:///etc/passwd"] {
            XCTAssertFalse(Internet.has(URL(string: bad)!), bad)
        }
        for good in ["https://1.1.1.1/x", "http://[2606:4700:4700::1111]/", "http://198.18.0.7/"] { XCTAssertTrue(Internet.has(URL(string: good)!), good) }
    }

    /// The core rule, as every session is made.
    func testNeverMobileData() {
        let c = Fetch.configuration()
        XCTAssertFalse(c.allowsCellularAccess || c.allowsExpensiveNetworkAccess || c.allowsConstrainedNetworkAccess)
        XCTAssertTrue(Networks(address: 0xAC14_0A02, mask: 0xFFFF_FFF0).hotspot)
        XCTAssertFalse(Networks(address: 0xC0A8_0102, mask: 0xFFFF_FF00).hotspot)
        XCTAssertEqual(Networks(address: 0xC0A8_0102, mask: 0xFFFF_FF00).neighbours.count, 253)
    }
}
