import Foundation

/// Downloads one part of a file and passes it on as it comes. Nothing is stored on this device.
final class Fetch: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private static let much = 4 << 20, little = 1 << 20     // bytes that may wait for the way to the computer

    private let line: Line, count: @Sendable (Int) -> Void
    private let lock = NSLock(), once = Once()
    private var waiting = 0, resting = false, good = false
    private var task: URLSessionDataTask?, finish: CheckedContinuation<Void, Never>?

    private init(_ line: Line, _ count: @escaping @Sendable (Int) -> Void) { self.line = line; self.count = count }

    static func configuration() -> URLSessionConfiguration {
        let c = URLSessionConfiguration.ephemeral
        c.allowsCellularAccess = false              // never mobile data, whatever the rest of the app thinks
        c.allowsExpensiveNetworkAccess = false
        c.allowsConstrainedNetworkAccess = false
        c.waitsForConnectivity = false
        c.timeoutIntervalForRequest = 20
        c.httpCookieStorage = nil
        c.httpShouldSetCookies = false
        c.urlCache = nil
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        return c
    }

    /// `ask` is what the computer wants: url, lo, hi, headers. Returns when everything has been passed on, or when it ended early.
    static func run(_ ask: [String: Any], _ line: Line, count: @escaping @Sendable (Int) -> Void) async {
        guard let text = ask["url"] as? String, let url = URL(string: text) ?? URL(string: text.addingPercentEncoding(withAllowedCharacters: .urlFragmentAllowed) ?? ""),
              let lo = (ask["lo"] as? NSNumber)?.int64Value, let hi = (ask["hi"] as? NSNumber)?.int64Value, lo >= 0, lo <= hi,
              await Task.detached(operation: { Internet.has(url) }).value else {
            try? await line.say(["no": "link"])
            return
        }
        var r = URLRequest(url: url)
        for (k, v) in ask["headers"] as? [String: String] ?? [:] where ["user-agent", "referer"].contains(k.lowercased()) { r.setValue(v, forHTTPHeaderField: k) }
        r.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
        r.setValue("bytes=\(lo)-\(hi)", forHTTPHeaderField: "Range")
        r.allowsCellularAccess = false
        r.allowsExpensiveNetworkAccess = false
        r.allowsConstrainedNetworkAccess = false
        let f = Fetch(line, count)
        // A session of its own: otherwise all parts would share one connection, and some sites limit each connection.
        let session = URLSession(configuration: configuration(), delegate: f, delegateQueue: nil)
        let task = session.dataTask(with: r)
        f.lock.withLock { f.task = task }
        line.watch { task.cancel() }
        await withTaskCancellationHandler {
            await withCheckedContinuation { go in
                f.lock.withLock { f.finish = go }
                task.resume()
            }
        } onCancel: { task.cancel() }
        session.invalidateAndCancel()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)                      // the computer decides where to go
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse, completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard let r = response as? HTTPURLResponse else { completionHandler(.cancel); return }
        let encoded = (r.value(forHTTPHeaderField: "Content-Encoding") ?? "identity").lowercased() != "identity"
        let code = encoded && r.statusCode == 206 ? 200 : r.statusCode      // it would be unpacked here, so it is not what the computer needs
        var head = "HTTP/1.1 \(code) -\r\n"
        for (k, v) in r.allHeaderFields where "\(k)".lowercased() != "set-cookie" {
            head += "\(k): \("\(v)".filter { $0 != "\r" && $0 != "\n" && $0 != "\r\n" })\r\n"
        }
        good = code == 206
        pass(Data((head + "\r\n").utf8), of: dataTask)
        completionHandler(good ? .allow : .cancel)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        var rest = data[...]
        while !rest.isEmpty {
            pass(rest.prefix(65536).copy, of: dataTask)
            rest = rest.dropFirst(65536)
        }
        count(data.count)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        // An early end is not an "end": the computer notices the missing bytes either way and asks again.
        line.post(.end) { [self] _ in once.run { lock.withLock { finish }?.resume() } }
    }

    /// The site may be faster than the way to the computer: then it has to wait.
    private func pass(_ data: Data, of task: URLSessionDataTask) {
        lock.lock()
        waiting += data.count
        if waiting > Fetch.much && !resting { resting = true; task.suspend() }
        lock.unlock()
        line.post(.data, data) { [self] error in
            if error != nil { task.cancel(); return }
            lock.lock()
            waiting -= data.count
            if resting && waiting < Fetch.little { resting = false; task.resume() }
            lock.unlock()
        }
    }
}
