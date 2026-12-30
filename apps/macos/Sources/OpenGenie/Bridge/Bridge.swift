import Foundation
import Network

/// Local WebSocket server for genie-core (03 §10). Loopback only, one authenticated client at a time.
final class Bridge {
    static let shared = Bridge()
    private var listener: NWListener?
    private var conn: NWConnection?            // the core: receives events
    private var expectedPID: pid_t?
    private(set) var managed = true
    private(set) var corePID: Int?
    let infoURL = Resources.supportDir.appendingPathComponent("bridge.json")
    private var others: [ObjectIdentifier: NWConnection] = [:]   // test/inspection clients: requests only
    private var pending: Set<ObjectIdentifier> = []
    let token = UUID().uuidString
    private(set) var port: UInt16 = 0
    var onConnected: (() -> Void)?
    var onDisconnected: (() -> Void)?
    var isConnected: Bool { conn != nil }

    func start(managed: Bool, ready: @escaping () -> Void) {
        self.managed = managed
        listen(port: 47821, ready: ready)
    }

    private func listen(port preferred: UInt16, ready: @escaping () -> Void) {
        do {
            let params = NWParameters.tcp
            params.requiredInterfaceType = .loopback
            let ws = NWProtocolWebSocket.Options()
            ws.autoReplyPing = true
            ws.maximumMessageSize = 64 << 20
            params.defaultProtocolStack.applicationProtocols.insert(ws, at: 0)
            let l = try NWListener(using: params, on: NWEndpoint.Port(rawValue: preferred)!)
            l.stateUpdateHandler = { [weak self, weak l] state in
                guard let self, let l, self.listener === l else { return }
                switch state {
                case .ready:
                    guard self.port == 0, let port = l.port else { return }
                    self.port = port.rawValue
                    do {
                        try self.writeInfo()
                        Log.info("bridge listening on 127.0.0.1:\(port), managed=\(self.managed)")
                        ready()
                    } catch {
                        Log.error("bridge discovery failed: \(error)")
                        self.stop()
                    }
                case .failed(let error):
                    Log.warn("bridge listener failed: \(error)")
                    if preferred != 0 && self.port == 0 { self.listen(port: 0, ready: ready) }
                default: break
                }
            }
            l.newConnectionHandler = { [weak self, weak l] c in
                guard let self, let l, self.listener === l else { c.cancel(); return }
                self.accept(c)
            }
            listener = l
            l.start(queue: .main)
        } catch {
            Log.warn("bridge port \(preferred) unavailable: \(error)")
            if preferred != 0 { listen(port: 0, ready: ready) }
        }
    }

    private func writeInfo() throws {
        let info: [String: Any] = ["port": Int(port), "token": token, "pid": Int(getpid()), "managed": managed]
        try JSONSerialization.data(withJSONObject: info).write(to: infoURL, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: infoURL.path)
    }

    func stop() {
        listener?.cancel(); listener = nil; port = 0
        if let data = try? Data(contentsOf: infoURL),
           let info = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           info.str("token") == token, info.int("pid") == Int(getpid()) {
            try? FileManager.default.removeItem(at: infoURL)
        }
        expectCore(nil)
        for c in others.values { c.cancel() }
        others.removeAll(); pending.removeAll()
    }

    // Called only by the supervisor, once a child is started or has definitely exited.
    func expectCore(_ pid: pid_t?) {
        expectedPID = pid
        if let c = conn, pid == nil {
            c.cancel()
            disconnected(c)
        }
    }

    private func disconnected(_ c: NWConnection) {
        pending.remove(ObjectIdentifier(c))
        others[ObjectIdentifier(c)] = nil
        guard conn === c else { return }
        conn = nil
        Log.info("core disconnected (pid \(corePID ?? 0))")
        corePID = nil
        onDisconnected?()
    }

    private func accept(_ c: NWConnection) {
        let id = ObjectIdentifier(c)
        pending.insert(id)
        c.stateUpdateHandler = { [weak self, weak c] st in
            guard let self, let c else { return }
            switch st {
            case .failed, .cancelled:
                self.disconnected(c)
            default: break
            }
        }
        c.start(queue: .main)
        receive(c)
    }

    private func receive(_ c: NWConnection) {
        c.receiveMessage { [weak self] data, _, _, err in
            guard let self else { return }
            let id = ObjectIdentifier(c)
            guard self.conn === c || self.others[id] != nil || self.pending.contains(id) else { c.cancel(); return }
            guard err == nil, let data else { self.disconnected(c); c.cancel(); return }
            if !data.isEmpty { self.handle(data, from: c) }
            if self.conn === c || self.others[id] != nil || self.pending.contains(id) { self.receive(c) }
        }
    }

    private func handle(_ data: Data, from c: NWConnection) {
        guard let msg = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return }
        let id = ObjectIdentifier(c)
        if pending.contains(id) {
            pending.remove(id)
            guard msg.str("hello") == token else { Log.warn("bridge: bad token, closing"); c.cancel(); return }
            if msg.str("role") == "test" {
                others[id] = c
                Log.info("test client connected")
                send(["event": "hello", "data": Router.status()], to: c)
            } else {
                // Even during startup/restart, reserve the event stream for our own child.
                // PID is a routing check in addition to the normal bridge authentication.
                let pid = msg.int("pid")
                guard msg.str("role") == "core", conn == nil,
                      !managed || (expectedPID != nil && pid == expectedPID.map(Int.init)) else {
                    Log.warn("bridge: refused extra core (pid \(pid ?? 0), expected \(expectedPID ?? 0))")
                    c.cancel()
                    return
                }
                conn = c
                corePID = pid
                Log.info("core connected (pid \(pid ?? 0))")
                send(["event": "hello", "data": Router.status()], to: c)
                onConnected?()
            }
            return
        }
        guard let method = msg.str("method") else { return }
        let params = msg.dict("params") ?? [:]
        let reqId = msg["id"] ?? NSNull()
        Router.handle(method, params) { [weak self, weak c] result in
            guard let c else { return }
            switch result {
            case .success(let r): self?.send(["id": reqId, "result": r], to: c)
            case .failure(let e): self?.send(["id": reqId, "error": ["code": e.code, "message": e.message]], to: c)
            }
        }
    }

    func emit(_ event: String, _ data: [String: Any] = [:]) {
        guard isConnected else { Log.info("event \(event) dropped (core not connected)"); return }
        if let c = conn { send(["event": event, "data": data], to: c) }
    }

    private func send(_ obj: [String: Any], to c: NWConnection) {
        let safe = JSONSerialization.isValidJSONObject(obj) ? obj : ["error": ["code": "encode", "message": "unencodable result"]]
        guard let d = try? JSONSerialization.data(withJSONObject: safe) else { return }
        let meta = NWProtocolWebSocket.Metadata(opcode: .text)
        let ctx = NWConnection.ContentContext(identifier: "msg", metadata: [meta])
        c.send(content: d, contentContext: ctx, isComplete: true, completion: .contentProcessed { e in
            if let e { Log.warn("bridge send: \(e)") }
        })
    }
}
