import Foundation
import Network

/// The core rule of PinDown lives here: this device never downloads with mobile data, because it costs money.
/// It helps only while Wi-Fi (or a network cable) carries its internet connection, and never on a phone's hotspot.
/// Fetch.swift and Line.swift forbid mobile data once more for every single connection. There is no setting for any of this.
final class Gate: @unchecked Sendable {
    private let everything = NWPathMonitor(), wifi = NWPathMonitor(requiredInterfaceType: .wifi), cable = NWPathMonitor(requiredInterfaceType: .wiredEthernet)
    private let lock = NSLock()
    private var paths: [ObjectIdentifier: NWPath] = [:]
    var changed: @Sendable () -> Void = {}

    init() {
        for m in [everything, wifi, cable] {
            m.pathUpdateHandler = { [weak self] path in
                guard let self else { return }
                self.lock.withLock { self.paths[ObjectIdentifier(m)] = path }
                self.changed()
            }
            m.start(queue: DispatchQueue(label: "app.pindown.gate"))
        }
    }

    deinit { for m in [everything, wifi, cable] { m.cancel() } }

    /// Why this device must not download now: "none", "metered", or "" if it may.
    var refusal: String {
        let (all, local) = lock.withLock { (paths[ObjectIdentifier(everything)], [wifi, cable].compactMap { paths[ObjectIdentifier($0)] }) }
        guard let all, all.status == .satisfied else { return "none" }
        if all.usesInterfaceType(.cellular) || all.isExpensive || all.isConstrained { return "metered" }
        let open = local.filter { $0.status == .satisfied }
        if open.isEmpty { return "none" }
        if !open.contains(where: { !$0.isExpensive && !$0.isConstrained }) { return "metered" }
        return Networks.mine().contains(where: \.hotspot) ? "metered" : ""
    }
}

/// The local networks this device is in.
struct Networks {
    let address: UInt32, mask: UInt32

    /// 172.20.10.0/28 is every iPhone's hotspot, 192.168.43.x that of older Android phones.
    var hotspot: Bool { address & 0xFFFF_FFF0 == 0xAC14_0A00 || address & 0xFFFF_FF00 == 0xC0A8_2B00 }

    static func mine() -> [Networks] {
        var list: UnsafeMutablePointer<ifaddrs>?, found: [Networks] = []
        guard getifaddrs(&list) == 0 else { return [] }
        defer { freeifaddrs(list) }
        var next = list
        while let i = next?.pointee {
            next = i.ifa_next
            guard let a = i.ifa_addr, a.pointee.sa_family == UInt8(AF_INET), let m = i.ifa_netmask,
                  String(cString: i.ifa_name).hasPrefix("en"), Int32(i.ifa_flags) & IFF_UP != 0 else { continue }
            let number = { (p: UnsafeMutablePointer<sockaddr>) in p.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { UInt32(bigEndian: $0.pointee.sin_addr.s_addr) } }
            found.append(Networks(address: number(a), mask: number(m)))
        }
        return found
    }

    /// Everybody on this network; at most about a thousand, the nearest ones.
    var neighbours: [UInt32] {
        let mask = max(mask, 0xFFFF_FC00), low = address & mask, high = low | ~mask
        return high - low < 3 ? [] : (low + 1..<high).filter { $0 != address }
    }

    static func text(_ a: UInt32) -> String { [24, 16, 8, 0].map { String(a >> $0 & 255) }.joined(separator: ".") }

    /// A question to every address, one by one: iOS keeps calls to everybody for apps with a special permission.
    /// Returns where `isAnswer` was satisfied, with the port it named. Blocks for up to two seconds.
    static func ask(_ question: Data, ports: [UInt16], isAnswer: (Data) -> UInt16?) -> String? {
        let s = socket(AF_INET, SOCK_DGRAM, 0)
        guard s >= 0 else { return nil }
        defer { close(s) }
        var wait = timeval(tv_sec: 0, tv_usec: 200_000)
        setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        for (n, there) in mine().flatMap(\.neighbours).enumerated() {
            for port in ports {
                var to = sockaddr_in()
                to.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
                to.sin_family = sa_family_t(AF_INET)
                to.sin_port = port.bigEndian
                to.sin_addr.s_addr = there.bigEndian
                _ = question.withUnsafeBytes { q in
                    withUnsafePointer(to: &to) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { sendto(s, q.baseAddress, q.count, 0, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
                }
            }
            if n % 64 == 63 { usleep(5000) }            // not all at once, or the system drops some
        }
        let end = Date().addingTimeInterval(1.5)
        var room = [UInt8](repeating: 0, count: 64)
        while Date() < end {
            var from = sockaddr_in(), size = socklen_t(MemoryLayout<sockaddr_in>.size)
            let n = withUnsafeMutablePointer(to: &from) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { recvfrom(s, &room, 64, 0, $0, &size) } }
            if n > 0, let port = isAnswer(Data(room[..<n])) { return "\(text(UInt32(bigEndian: from.sin_addr.s_addr))):\(port)" }
        }
        return nil
    }
}

/// May a computer ask for this address? Only for what is on the internet: nobody may look into the user's home network.
enum Internet {
    static var localAllowed = false             // for tests

    static func has(_ url: URL) -> Bool {
        guard ["http", "https"].contains(url.scheme?.lowercased()), var host = url.host, !host.isEmpty else { return false }
        if localAllowed { return true }
        host = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        var hints = addrinfo(), list: UnsafeMutablePointer<addrinfo>?
        hints.ai_socktype = SOCK_STREAM
        guard getaddrinfo(host, nil, &hints, &list) == 0 else { return false }
        defer { freeaddrinfo(list) }
        var next = list, any = false
        while let i = next?.pointee {
            next = i.ai_next
            any = true
            if i.ai_family == AF_INET {
                let a = i.ai_addr.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { UInt32(bigEndian: $0.pointee.sin_addr.s_addr) }
                if !isPublic(a) { return false }
            } else if i.ai_family == AF_INET6 {
                let a = i.ai_addr.withMemoryRebound(to: sockaddr_in6.self, capacity: 1) { withUnsafeBytes(of: $0.pointee.sin6_addr) { [UInt8]($0) } }
                if !isPublic(a) { return false }
            }
        }
        return any
    }

    /// 198.18.0.0/15 is allowed: some proxy programs give every site an address from there.
    static func isPublic(_ a: UInt32) -> Bool {
        let closed: [(UInt32, UInt32)] = [(0, 8), (0x0A00_0000, 8), (0x6440_0000, 10), (0x7F00_0000, 8), (0xA9FE_0000, 16), (0xAC10_0000, 12), (0xC000_0000, 24),
                                          (0xC000_0200, 24), (0xC0A8_0000, 16), (0xC633_6400, 24), (0xCB00_7100, 24), (0xE000_0000, 3)]
        return !closed.contains { a >> (32 - $0.1) == $0.0 >> (32 - $0.1) }
    }

    static func isPublic(_ a: [UInt8]) -> Bool {
        if a.prefix(12).elementsEqual([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xFF]) || a.prefix(12).elementsEqual([0, 0x64, 0xFF, 0x9B, 0, 0, 0, 0, 0, 0, 0, 0]) {
            return isPublic(a.suffix(4).reduce(0) { $0 << 8 | UInt32($1) })
        }
        return a[0] & 0xE0 == 0x20 && !(a[0] == 0x20 && a[1] == 0x01 && a[2] == 0x0D && a[3] == 0xB8)       // 2000::/3
    }
}
