import AppKit

/// Live sources (docs/02 §7.12): a card's spec says where its data comes from —
///   "sources": {"stats": {"url": "http://127.0.0.1:8000/stats", "every": 5}, "log": {"url": "svc://app/events", "stream": true}}
/// — and the app fetches it itself (not the card's web page): it keeps going while the card is folded into the screen
/// edge, with no WebKit timer throttling. Every value (or error) goes to the card as GenieUI.data({name, value | error}),
/// which redraws the blocks that show {{name.path}} and tells the card's canvases (Genie.on('data')).
/// Only this Mac: http(s)://127.0.0.1 · localhost · ::1, or svc://<service>/<path> (a card service, §7.13).
final class CardSources: NSObject, URLSessionDataDelegate {
    static let shared = CardSources()

    /// Card services: name → base URL ("http://127.0.0.1:41234"); svc://name/... goes there.
    var services: [String: String] = [:]
    /// (card id, {name, value} or {name, error}) — Cards hands it to the card's page.
    var deliver: ((String, [String: Any]) -> Void)?

    private struct Src {
        let card: String, name: String, url: String, every: Double, method: String
        let headers: [String: String], body: String?, path: String?, stream: Bool
        var key: String { "\(card)|\(name)" }
    }
    private var specs: [String: String] = [:]              // card → its sources as JSON (to notice changes)
    private var timers: [String: Timer] = [:]              // card|name → poll timer
    private var polls: [String: Src] = [:]                 // card|name → the polled source (to fetch again at once)
    private var fails: [String: Int] = [:]                 // card|name → failures in a row (quick retries)
    private var streams: [String: URLSessionDataTask] = [:] // card|name → SSE task
    private var buffers: [Int: Data] = [:]                 // SSE task id → unparsed bytes
    private var streamOf: [Int: Src] = [:]
    private var backoff: [String: Double] = [:]
    private var inFlight: Set<String> = []
    private lazy var streamSession: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 3600   // a stream may stay quiet for a long time
        c.timeoutIntervalForResource = 7 * 24 * 3600
        return URLSession(configuration: c, delegate: self, delegateQueue: .main)
    }()

    /// A card was shown or re-rendered: start, restart or stop its sources (nothing happens when they didn't change).
    func set(_ card: String, _ sources: Any?) {
        let dict = (sources as? [String: Any]) ?? [:]
        let json = (try? JSONSerialization.data(withJSONObject: dict, options: [.sortedKeys])).flatMap { String(data: $0, encoding: .utf8) } ?? ""
        if specs[card] == json && !dict.isEmpty { return }
        remove(card)
        guard !dict.isEmpty else { return }
        specs[card] = json
        for (name, v) in dict.prefix(12) {
            guard let d = v as? [String: Any], let url = d.str("url") else {
                deliver?(card, ["name": name, "error": "数据源「\(name)」需要 url"])
                continue
            }
            var headers: [String: String] = [:]
            (d["headers"] as? [String: Any])?.forEach { headers[$0.key] = "\($0.value)" }
            var body = d.str("body")
            if body == nil, let b = d["body"], JSONSerialization.isValidJSONObject(b) {
                body = (try? JSONSerialization.data(withJSONObject: b)).flatMap { String(data: $0, encoding: .utf8) }
                if headers.keys.first(where: { $0.lowercased() == "content-type" }) == nil { headers["Content-Type"] = "application/json" }
            }
            let s = Src(card: card, name: name, url: url, every: max(1, d.num("every") ?? 5),
                        method: (d.str("method") ?? (body != nil ? "POST" : "GET")).uppercased(),
                        headers: headers, body: body, path: d.str("path"), stream: d.bool("stream") ?? false)
            if s.stream { openStream(s) } else { poll(s, every: s.every) }
        }
    }

    func remove(_ card: String) {
        specs.removeValue(forKey: card)
        for k in timers.keys where k.hasPrefix(card + "|") { timers.removeValue(forKey: k)?.invalidate() }
        polls = polls.filter { !$0.key.hasPrefix(card + "|") }
        fails = fails.filter { !$0.key.hasPrefix(card + "|") }
        for k in streams.keys where k.hasPrefix(card + "|") {
            if let t = streams.removeValue(forKey: k) { streamOf.removeValue(forKey: t.taskIdentifier); buffers.removeValue(forKey: t.taskIdentifier); t.cancel() }
        }
        backoff = backoff.filter { !$0.key.hasPrefix(card + "|") }
    }

    /// svc://name/path → the service's address; anything that isn't this Mac is refused. (also used by a canvas fetch)
    struct Refused: Error { let why: String }
    static func resolve(_ raw: String, services: [String: String]) -> Result<URL, Refused> {
        if raw.lowercased().hasPrefix("svc://") {
            let rest = raw.dropFirst(6)
            let name = String(rest.prefix { $0 != "/" && $0 != "?" }).lowercased()
            guard let base = services[name] else {
                return .failure(Refused(why: "服务「\(name)」还没有（没建、还没得到用户允许，或名字不对）：genie_service status 看看"))
            }
            let tail = String(rest.dropFirst(name.count))
            guard let u = URL(string: base + (tail.isEmpty ? "/" : tail)) else { return .failure(Refused(why: "地址不对：\(raw)")) }
            return .success(u)
        }
        guard let u = URL(string: raw), let scheme = u.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = u.host?.lowercased(), ["127.0.0.1", "localhost", "::1"].contains(host) else {
            return .failure(Refused(why: "只能是这台 Mac 上的地址（127.0.0.1 / localhost / svc://服务名）：\(raw)"))
        }
        return .success(u)
    }

    // MARK: polling

    private func poll(_ s: Src, every: Double) {
        polls[s.key] = s
        fetch(s)
        let t = Timer(timeInterval: every, repeats: true) { [weak self] _ in self?.fetch(s) }
        t.tolerance = min(1, every * 0.1)
        RunLoop.main.add(t, forMode: .common)
        timers[s.key] = t
    }

    /// A failed fetch is tried again soon (1, 2, 4… s, never later than its own `every`): a card service that is still
    /// starting — the card just brought it up — shows its data within a second or two, not a whole period later.
    private func failed(_ s: Src, _ why: String) {
        deliver?(s.card, ["name": s.name, "error": why])
        let n = (fails[s.key] ?? 0) + 1
        fails[s.key] = n
        let wait = min(pow(2, Double(n - 1)), 16)
        guard wait < s.every - 0.5 else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in
            guard let self, self.timers[s.key] != nil, self.polls[s.key] != nil else { return }
            self.fetch(s)
        }
    }

    private func fetch(_ s: Src) {
        guard !inFlight.contains(s.key) else { return }   // the last one is still out: don't pile up
        let url: URL
        switch Self.resolve(s.url, services: services) {
        case .success(let u): url = u
        case .failure(let r): failed(s, r.why); return
        }
        var req = URLRequest(url: url, timeoutInterval: min(30, max(5, s.every * 2)))
        req.httpMethod = s.method
        s.headers.forEach { req.setValue($0.value, forHTTPHeaderField: $0.key) }
        if let b = s.body { req.httpBody = b.data(using: .utf8) }
        inFlight.insert(s.key)
        URLSession.shared.dataTask(with: req) { [weak self] data, resp, err in
            DispatchQueue.main.async {
                guard let self else { return }
                self.inFlight.remove(s.key)
                guard self.specs[s.card] != nil else { return }   // the card went away meanwhile
                let svc = s.url.lowercased().hasPrefix("svc://") ? "（\(s.url)；服务没在运行的话 genie_service status / logs 看看）" : ""
                if let err { self.failed(s, "\(s.method) \(url.absoluteString)：\(err.localizedDescription)\(svc)"); return }
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                guard (200..<400).contains(code) else {
                    let tail = String(decoding: (data ?? Data()).prefix(200), as: UTF8.self)
                    self.failed(s, "\(s.method) \(url.absoluteString) → HTTP \(code) \(tail)"); return
                }
                self.fails[s.key] = nil
                self.emit(s, data ?? Data())
            }
        }.resume()
    }

    private func emit(_ s: Src, _ data: Data) {
        let bytes = data.prefix(1_000_000)
        var value: Any = String(decoding: bytes, as: UTF8.self)
        if let j = try? JSONSerialization.jsonObject(with: bytes, options: [.fragmentsAllowed]) { value = j }
        if let path = s.path, !path.isEmpty {
            guard let v = Self.dig(value, path) else {
                deliver?(s.card, ["name": s.name, "error": "返回里没有「\(path)」"]); return
            }
            value = v
        }
        deliver?(s.card, ["name": s.name, "value": value])
    }

    /// "data.items[0].name" / "data.items.0.name" into a JSON value.
    static func dig(_ v: Any, _ path: String) -> Any? {
        var cur: Any? = v
        for part in path.replacingOccurrences(of: "[", with: ".").replacingOccurrences(of: "]", with: "").split(separator: ".") {
            let k = String(part)
            if let d = cur as? [String: Any] { cur = d[k] }
            else if let a = cur as? [Any], let i = Int(k), i >= 0, i < a.count { cur = a[i] }
            else { return nil }
        }
        return cur
    }

    // MARK: server-sent events

    private func openStream(_ s: Src) {
        let url: URL
        switch Self.resolve(s.url, services: services) {
        case .success(let u): url = u
        case .failure(let r):
            deliver?(s.card, ["name": s.name, "error": r.why])
            retry(s)
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = s.method
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        s.headers.forEach { req.setValue($0.value, forHTTPHeaderField: $0.key) }
        if let b = s.body { req.httpBody = b.data(using: .utf8) }
        let t = streamSession.dataTask(with: req)
        streams[s.key] = t
        streamOf[t.taskIdentifier] = s
        buffers[t.taskIdentifier] = Data()
        t.resume()
    }

    private func retry(_ s: Src) {
        let wait = min(30, (backoff[s.key] ?? 1) * 2)
        backoff[s.key] = wait
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in
            guard let self, self.specs[s.card] != nil, self.streams[s.key] == nil else { return }
            self.openStream(s)
        }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if let s = streamOf[dataTask.taskIdentifier], !(200..<300).contains(code) {
            deliver?(s.card, ["name": s.name, "error": "\(s.url) → HTTP \(code)"])
            completionHandler(.cancel)
            return
        }
        if let s = streamOf[dataTask.taskIdentifier] { backoff[s.key] = 1 }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let s = streamOf[dataTask.taskIdentifier] else { return }
        var buf = (buffers[dataTask.taskIdentifier] ?? Data()) + data
        // Events end with a blank line (\n\n, or \r\n\r\n). Cut on the bytes and decode whole events only: a chunk
        // can end in the middle of a character (Chinese is 3 bytes), and decoding it then would garble it.
        var parts: [String] = []
        while let end = Self.eventEnd(buf) {
            parts.append(String(decoding: buf[buf.startIndex..<end.lowerBound], as: UTF8.self))
            buf = Data(buf[end.upperBound...])
        }
        if buf.count > 2_000_000 { buf = Data() }   // a "stream" that never ends an event
        buffers[dataTask.taskIdentifier] = buf
        for ev in parts {
            let lines = ev.replacingOccurrences(of: "\r\n", with: "\n").split(separator: "\n", omittingEmptySubsequences: false)
            let payload = lines.filter { $0.hasPrefix("data:") }.map { l -> String in
                var x = l.dropFirst(5); if x.hasPrefix(" ") { x = x.dropFirst() }; return String(x)
            }.joined(separator: "\n")
            guard !payload.isEmpty else { continue }   // comments, retry:, id: only
            emit(s, Data(payload.utf8))
        }
    }

    /// Where the first event in `buf` ends: its blank line (\n\n or \r\n\r\n), whichever comes first.
    static func eventEnd(_ buf: Data) -> Range<Data.Index>? {
        let a = buf.range(of: Data("\n\n".utf8)), b = buf.range(of: Data("\r\n\r\n".utf8))
        switch (a, b) {
        case let (x?, y?): return x.lowerBound <= y.lowerBound ? x : y
        case let (x?, nil): return x
        case let (nil, y?): return y
        default: return nil
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let s = streamOf.removeValue(forKey: task.taskIdentifier) else { return }
        buffers.removeValue(forKey: task.taskIdentifier)
        guard streams[s.key] === task as? URLSessionDataTask else { return }   // replaced or removed
        streams.removeValue(forKey: s.key)
        if let e = error as NSError?, e.code == NSURLErrorCancelled, specs[s.card] == nil { return }
        deliver?(s.card, ["name": s.name, "error": "推送断开了：\(error?.localizedDescription ?? "服务结束了这条连接")，稍后重连"])
        retry(s)
    }

    /// Services moved (started, new port, approved): sources that use svc:// fetch again / reconnect right away.
    func servicesChanged() {
        for (k, s) in polls where s.url.lowercased().hasPrefix("svc://") && timers[k] != nil {
            fails[k] = nil
            fetch(s)
        }
        for (k, t) in streams where (streamOf[t.taskIdentifier]?.url.lowercased().hasPrefix("svc://") ?? false) {
            if let s = streamOf[t.taskIdentifier] {
                streams.removeValue(forKey: k)
                streamOf.removeValue(forKey: t.taskIdentifier)
                t.cancel()
                openStream(s)
            }
        }
    }
}
