import Foundation

extension Notification.Name {
    /// genie-core pushed a new `sys.core_status`, or the core connected / went away.
    static let genieCoreStatus = Notification.Name("genie.core.status")
}

/// The app's view of genie-core for settings (docs/07): request/response over the bridge
/// (event `settings.rpc` → call `settings.reply`) and the last `sys.core_status` the core pushed.
final class CoreLink {
    static let shared = CoreLink()
    typealias Done = (Result<Any, HandsError>) -> Void

    private(set) var status: [String: Any] = [:]
    private var pending: [String: Done] = [:]
    private var seq = 0

    var connected: Bool { Bridge.shared.isConnected }

    func call(_ method: String, _ params: [String: Any] = [:], timeout: Double = 30, done: @escaping Done) {
        guard connected else {
            done(.failure(HandsError(code: "offline", message: "genie-core 未连接")))
            return
        }
        seq += 1
        let id = "s\(seq)"
        pending[id] = done
        Bridge.shared.emit("settings.rpc", ["id": id, "method": method, "params": params])
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout) { [weak self] in
            self?.pending.removeValue(forKey: id)?(.failure(HandsError(code: "timeout", message: "genie-core 没有响应")))
        }
    }

    /// `settings.reply` from the core.
    func reply(_ p: [String: Any]) {
        guard let id = p.str("id"), let done = pending.removeValue(forKey: id) else { return }
        if let e = p.dict("error") {
            done(.failure(HandsError(code: e.str("code") ?? "error", message: e.str("message") ?? "出错了")))
        } else {
            done(.success(p["result"] ?? [String: Any]()))
        }
    }

    /// `sys.core_status` from the core.
    func update(_ p: [String: Any]) {
        status = p
        if let th = p.dict("plugins")?["themes"] as? [[String: Any]] { Theme.setPlugins(th) }   // plugin themes (docs/11 §4.2)
        if let ap = p.dict("plugins")?["appearance"] as? [String: Any] {   // plugin idle acts (docs/11 §4.2)
            PluginActs.set(ap["idleActs"] as? [[String: Any]] ?? [])
        }
        NotificationCenter.default.post(name: .genieCoreStatus, object: nil)
    }

    func connectionChanged() {
        if !connected {
            status = [:]
            let waiting = pending
            pending.removeAll()
            for done in waiting.values { done(.failure(HandsError(code: "offline", message: "genie-core 连接断开了"))) }
        }
        NotificationCenter.default.post(name: .genieCoreStatus, object: nil)
    }

    // MARK: Summary for the menu

    var name: String { status.str("name") ?? "Genie" }

    /// One short line: what the voice front is doing and which brain model thinks.
    var summary: (text: String, tone: Tone) {
        guard connected else { return ("大脑未连接 · 正在重启…", .bad) }
        let front = status.dict("front") ?? [:]
        let brain = status.dict("brain") ?? [:]
        let model = brain.str("model") ?? ""
        let brainPart = (brain.bool("configured") ?? true) ? model : "大脑未配置"
        switch front.str("state") {
        case "live": return ("正在听 · \(brainPart)", .ok)
        case "connecting": return ("语音连接中… · \(brainPart)", .busy)
        case "error": return ("语音连接失败 · \(brainPart)", .bad)
        case "unconfigured": return ("文字模式 · \(brainPart)", .idle)
        case "off": return ("语音已关闭 · \(brainPart)", .idle)
        default: return (status.isEmpty ? "已连接" : brainPart, (brain.bool("configured") ?? true) ? .ok : .bad)
        }
    }
    enum Tone { case ok, busy, idle, bad }
}
