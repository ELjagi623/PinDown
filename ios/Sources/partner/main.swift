import Foundation
import PinDownKit

// Behaves like the iPhone app, for tests against the real program: partner "pindown://pair?..." [--local]
// Pairs, then helps until its input ends.
final class Memory: Vault, @unchecked Sendable {
    var data: Data?
    func load() -> Data? { data }
    func save(_ d: Data) { data = d }
}
guard CommandLine.arguments.count > 1, let url = URL(string: CommandLine.arguments[1]), let i = Helper.Invitation(url) else { print("bad link"); exit(2) }
if CommandLine.arguments.contains("--local") { Helper.allowLocalLinks() }
Task { @MainActor in
    let h = Helper(name: "Swift iPhone", kind: "iphone", vault: Memory())
    h.begun = { print("begin", $0, $1); fflush(stdout) }
    let good = await h.pair(i)
    print(good ? "paired with \(h.computers[0].name)" : "not paired")
    fflush(stdout)
    if !good { exit(1) }
    while true {
        try? await Task.sleep(nanoseconds: 1_000_000_000)
        print("state", h.computers.map { "\($0.name)=\(h.states[$0.id].map { "\($0)" } ?? "-")" }, "trouble", h.trouble, "passed", h.passed)
        fflush(stdout)
    }
}
DispatchQueue.global().async { while readLine() != nil {}; exit(0) }
dispatchMain()
