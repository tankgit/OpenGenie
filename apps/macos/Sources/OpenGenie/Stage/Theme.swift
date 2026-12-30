import AppKit
import simd

/// Colour themes (docs/02 §3.1): the same four roles — the body (ion), listening / working (tide), thinking (orchid),
/// speaking / confirming (ember) — in different palettes. The orb, the edge glow, the dust, the cards, the subtitle
/// chips and the settings page all read from here, so switching a theme recolours Genie everywhere at once.
/// Plugins add themes of the same shape (docs/11 §4.2): genie-core sends them (`plugins.push`, core.status.plugins.themes);
/// the app keeps the last list it got, so a plugin theme still works before the core connects, and falls back to the
/// default theme when its plugin is switched off or removed.
enum Theme {
    struct Palette {
        let id: String
        let name: String
        let ion: UInt32, tide: UInt32, orchid: UInt32, ember: UInt32
        var plugin: String? = nil   // the plugin's name, for a plugin theme
    }

    static let builtin: [Palette] = [
        Palette(id: "starlight", name: "星光", ion: 0x7C8CFF, tide: 0x5EE6C8, orchid: 0xC48BFF, ember: 0xFFB48A),
        Palette(id: "aurora", name: "极光", ion: 0x5EE6A8, tide: 0x6CCBFF, orchid: 0xA98BFF, ember: 0xFFD27A),
        Palette(id: "sakura", name: "樱花", ion: 0xFF8FB8, tide: 0x7FD8E8, orchid: 0xC79BFF, ember: 0xFFC59A),
        Palette(id: "amber", name: "琥珀", ion: 0xFFB85C, tide: 0x7DDDC0, orchid: 0xFF8FA8, ember: 0xFFE08A),
        Palette(id: "ocean", name: "深海", ion: 0x4FA8FF, tide: 0x3EE0D0, orchid: 0x8C9BFF, ember: 0xFFB27A),
        Palette(id: "neon", name: "霓虹", ion: 0xFF4FD8, tide: 0x3DFFB0, orchid: 0x9A6BFF, ember: 0xFFE14D),
        Palette(id: "moon", name: "月白", ion: 0xD6DCEB, tide: 0xA8E6D6, orchid: 0xCBBEF2, ember: 0xF2D2B6),
    ]

    /// Themes from enabled plugins (the last list genie-core sent; cached across launches).
    private(set) static var plugins: [Palette] = loadCache()
    private static let cacheKey = "pluginThemes"

    static var all: [Palette] { builtin + plugins }

    static var current: Palette { all.first { $0.id == Prefs.theme } ?? builtin[0] }

    /// genie-core's list of plugin themes. Bad entries (not #RRGGBB, a built-in id) are dropped; when what is on
    /// screen changes (the chosen plugin theme appeared or went away) everything is recoloured.
    static func setPlugins(_ list: [[String: Any]]) {
        let next = list.compactMap(palette)
        guard next.map(\.id) != plugins.map(\.id) || next.map(signature) != plugins.map(signature) else { return }
        let before = current.id
        plugins = next
        UserDefaults.standard.set(next.map(dict), forKey: cacheKey)
        if current.id != before || plugins.contains(where: { $0.id == current.id }) { apply() } else { SettingsWindow.shared.pushApp() }
    }

    private static func signature(_ p: Palette) -> String { "\(p.id)|\(p.name)|\(p.ion)|\(p.tide)|\(p.orchid)|\(p.ember)" }

    private static func palette(_ d: [String: Any]) -> Palette? {
        guard let id = d["id"] as? String, !id.isEmpty, !builtin.contains(where: { $0.id == id }),
              let name = d["name"] as? String, !name.isEmpty,
              let ion = parse(d["ion"]), let tide = parse(d["tide"]), let orchid = parse(d["orchid"]), let ember = parse(d["ember"]) else { return nil }
        return Palette(id: id, name: name, ion: ion, tide: tide, orchid: orchid, ember: ember,
                       plugin: (d["plugin_name"] as? String) ?? (d["plugin"] as? String) ?? "插件")
    }

    /// "#RRGGBB" → 0xRRGGBB (anything else: nil).
    static func parse(_ v: Any?) -> UInt32? {
        guard let s = v as? String, s.count == 7, s.hasPrefix("#") else { return nil }
        let hex = s.dropFirst()
        guard hex.allSatisfy(\.isHexDigit) else { return nil }
        return UInt32(hex, radix: 16)
    }

    private static func dict(_ p: Palette) -> [String: Any] {
        ["id": p.id, "name": p.name, "ion": hex(p.ion), "tide": hex(p.tide), "orchid": hex(p.orchid), "ember": hex(p.ember),
         "plugin_name": p.plugin ?? ""]
    }

    private static func loadCache() -> [Palette] {
        ((UserDefaults.standard.array(forKey: cacheKey) as? [[String: Any]]) ?? []).compactMap(palette)
    }

    /// Set the palette without telling anyone (at launch, before anything is drawn).
    static func load() { use(current) }

    /// Put a palette into the shared hues (the render test also uses it to show each theme).
    static func use(_ p: Palette) {
        Hue.ion = vec(p.ion); Hue.tide = vec(p.tide); Hue.orchid = vec(p.orchid); Hue.ember = vec(p.ember)
    }

    /// Switch everything that is already on screen: the orb and dust pick the new hues up on the next frame (the edge
    /// glow eases toward them), web pages get new CSS variables, the settings page repaints.
    static func apply() {
        load()
        GlassPanel.broadcastTheme()
        Stage.shared.wake()
        SenseFan.shared.refresh()
        SettingsWindow.shared.pushApp()
    }

    static func hex(_ v: UInt32) -> String { String(format: "#%06X", v) }

    /// For the web pages: {ion, tide, orchid, ember} as CSS colours.
    static var css: [String: String] {
        let p = current
        return ["ion": hex(p.ion), "tide": hex(p.tide), "orchid": hex(p.orchid), "ember": hex(p.ember)]
    }

    static var cssJSON: String {
        let d = (try? JSONSerialization.data(withJSONObject: css)) ?? Data("{}".utf8)
        return String(data: d, encoding: .utf8) ?? "{}"
    }

    /// The list for the settings page.
    static var catalog: [[String: Any]] {
        all.map {
            var d: [String: Any] = ["id": $0.id, "name": $0.name, "ion": hex($0.ion), "tide": hex($0.tide), "orchid": hex($0.orchid), "ember": hex($0.ember)]
            if let p = $0.plugin { d["plugin"] = p }
            return d
        }
    }

    private static func vec(_ v: UInt32) -> SIMD4<Float> {
        SIMD4(Float((v >> 16) & 0xFF) / 255, Float((v >> 8) & 0xFF) / 255, Float(v & 0xFF) / 255, 0)
    }
}
