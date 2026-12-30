import AppKit
import simd

/// Idle acts that plugins add (docs/11 §4.2 `contributes.appearance.idleActs`): pure data, never plugin code. Each one
/// is a named variation of a built-in act (Ember.Act) — the app draws it with its own code — with an optional length
/// and prop colour. genie-core sends the list (`plugins.push`, core.status.plugins.appearance); the app checks every
/// entry again (unknown base, bad id / name / colour / length, unknown fields → dropped), keeps the last list so the
/// acts still play before the core connects, and forgets them as soon as their plugin is switched off or removed.
enum PluginActs {
    struct Entry: Equatable {
        let id: String          // plugin:<plugin id>:<act id>
        let name: String
        let base: Ember.Act
        let duration: Double?   // seconds, 4…120
        let tint: UInt32?       // the props' colour (#RRGGBB)
        let plugin: String      // the plugin's name, for the settings page

        var hue: SIMD4<Float>? {
            guard let t = tint else { return nil }
            return SIMD4(Float((t >> 16) & 0xFF) / 255, Float((t >> 8) & 0xFF) / 255, Float(t & 0xFF) / 255, 0)
        }
    }

    private(set) static var all: [Entry] = loadCache()
    private static let cacheKey = "pluginIdleActs"
    private static let fields: Set<String> = ["id", "name", "base", "base_name", "duration", "tint", "plugin", "plugin_name"]

    static func entry(_ id: String) -> Entry? { all.first { $0.id == id } }

    /// genie-core's current list. Changes reach the settings page (设置 › 性格 › 待机小动作).
    static func set(_ list: [[String: Any]]) {
        let next = list.compactMap(parse)
        guard next != all else { return }
        all = next
        UserDefaults.standard.set(next.map(dict), forKey: cacheKey)
        SettingsWindow.shared.pushApp()
    }

    /// The settings page's list entries for the plugin acts.
    static var catalog: [[String: Any]] {
        all.map { ["id": $0.id, "name": $0.name, "plugin": $0.plugin, "base": $0.base.rawValue] }
    }

    static func parse(_ d: [String: Any]) -> Entry? {
        guard Set(d.keys).isSubset(of: fields),
              let id = d["id"] as? String, valid(id),
              let name = (d["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !name.isEmpty, name.count <= 24,
              let raw = d["base"] as? String, let base = Ember.Act(rawValue: raw) else { return nil }
        var duration: Double?
        if let v = d["duration"] {
            guard let n = (v as? NSNumber)?.doubleValue, !(v is Bool), n >= 4, n <= 120 else { return nil }
            duration = n
        }
        var tint: UInt32?
        if let v = d["tint"] {
            guard let t = Theme.parse(v) else { return nil }
            tint = t
        }
        let plugin = (d["plugin_name"] as? String) ?? (d["plugin"] as? String) ?? "插件"
        return Entry(id: id, name: name, base: base, duration: duration, tint: tint, plugin: plugin)
    }

    /// plugin:<plugin id>:<act id> — the same shape genie-core checks.
    private static func valid(_ id: String) -> Bool {
        let parts = id.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0] == "plugin" else { return false }
        let pid = parts[1], act = parts[2]
        let pidOK = pid.count >= 3 && pid.count <= 64 && pid.allSatisfy { ($0.isASCII && ($0.isLowercase || $0.isNumber)) || $0 == "." || $0 == "-" }
        let actOK = !act.isEmpty && act.count <= 32 && act.allSatisfy { ($0.isASCII && ($0.isLowercase || $0.isNumber)) || $0 == "_" || $0 == "-" }
        return pidOK && actOK
    }

    private static func dict(_ e: Entry) -> [String: Any] {
        var d: [String: Any] = ["id": e.id, "name": e.name, "base": e.base.rawValue, "plugin_name": e.plugin]
        if let n = e.duration { d["duration"] = n }
        if let t = e.tint { d["tint"] = Theme.hex(t) }
        return d
    }

    private static func loadCache() -> [Entry] {
        ((UserDefaults.standard.array(forKey: cacheKey) as? [[String: Any]]) ?? []).compactMap(parse)
    }
}
