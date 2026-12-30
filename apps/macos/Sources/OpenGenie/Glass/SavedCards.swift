import AppKit
import WebKit

/// Cards the user kept (docs/02 §7.8): the save button in a card's header, or 右键 › 保存卡片. What is kept is what the
/// card holds right now — its GenieUI spec with every update applied — plus its size if it was sized by hand, whether
/// it was pinned, its text (for search) and a thumbnail. 设置 › 卡片 lists them, previews them and puts one back on the
/// desktop. Files (0600): saved-cards/cards.json and saved-cards/<id>.jpg in the support folder.
final class SavedCards {
    static let shared = SavedCards(dir: Resources.supportDir.appendingPathComponent("saved-cards", isDirectory: true))

    let dir: URL
    private(set) var entries: [[String: Any]] = []
    /// Bumps on every change (the settings page reloads its list when it moves).
    private(set) var rev = 0
    /// Cards on screen this run → the entry they were saved as (card ids like c_3 start over each run, so this is
    /// never written down; a card put back from the list is "saved.<entry id>").
    private var live: [String: String] = [:]
    var onChange: (() -> Void)?

    init(dir: URL) {
        self.dir = dir
        load()
    }

    private var index: URL { dir.appendingPathComponent("cards.json") }
    func thumbURL(_ id: String) -> URL { dir.appendingPathComponent("\(id).jpg") }

    private func load() {
        guard let data = try? Data(contentsOf: index),
              let arr = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { return }
        entries = arr.filter { $0.str("id") != nil }
    }

    private func persist() {
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            let data = try JSONSerialization.data(withJSONObject: entries, options: [.sortedKeys])
            try data.write(to: index, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: index.path)
        } catch {
            Log.warn("saved cards: could not write \(index.path): \(error.localizedDescription)")
        }
        rev += 1
        onChange?()
    }

    func entry(_ id: String) -> [String: Any]? { entries.first { $0.str("id") == id } }

    /// The entry an on-screen card is saved as, if any.
    func entryId(for cid: String) -> String? {
        if cid.hasPrefix("saved."), entry(String(cid.dropFirst(6))) != nil { return String(cid.dropFirst(6)) }
        return live[cid].flatMap { entry($0) != nil ? $0 : nil }
    }
    func isSaved(_ cid: String) -> Bool { entryId(for: cid) != nil }

    /// The card left the screen: forget which entry it was (the entry itself stays).
    func forget(_ cid: String) { live.removeValue(forKey: cid) }

    /// Keep (or update) a card. `size`: the card's size when it was sized by hand. `panel` gives the thumbnail.
    func save(from cid: String, spec: [String: Any], text: String, size: CGSize?, pinned: Bool, panel: GlassPanel?,
              done: @escaping (String?) -> Void) {
        guard JSONSerialization.isValidJSONObject(spec) else { done(nil); return }
        let id = entryId(for: cid) ?? String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(10)).lowercased()
        var e: [String: Any] = [
            "id": id, "title": spec.str("title") ?? "", "kind": spec.str("kind") ?? "panel",
            "savedAt": Date().timeIntervalSince1970, "spec": spec, "text": String(text.prefix(2000)), "pinned": pinned,
        ]
        if let size, size.width > 0 || size.height > 0 { e["w"] = Double(size.width); e["h"] = Double(size.height) }
        let finish = { [weak self] (jpeg: Data?) in
            guard let self else { return }
            if let jpeg {
                try? FileManager.default.createDirectory(at: self.dir, withIntermediateDirectories: true,
                                                         attributes: [.posixPermissions: 0o700])
                if (try? jpeg.write(to: self.thumbURL(id), options: .atomic)) != nil {
                    try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: self.thumbURL(id).path)
                }
            }
            if let i = self.entries.firstIndex(where: { $0.str("id") == id }) {
                e["created"] = self.entries[i]["created"] ?? e["savedAt"]
                // a plugin card set's card stays marked as the plugin's (docs/11 §5): its uninstall may offer to remove it
                for k in ["origin", "presetKey"] { if let v = self.entries[i][k] { e[k] = v } }
                self.entries.remove(at: i)
            } else {
                e["created"] = e["savedAt"]
            }
            self.entries.insert(e, at: 0)   // newest first
            self.live[cid] = id
            self.persist()
            Log.info("saved card \(cid) as \(id) (\(e.str("title") ?? ""))")
            done(id)
        }
        if let panel { Self.thumbnail(panel, done: finish) } else { finish(nil) }
    }

    func remove(_ id: String) {
        entries.removeAll { $0.str("id") == id }
        try? FileManager.default.removeItem(at: thumbURL(id))
        live = live.filter { $0.value != id }
        persist()
    }

    func rename(_ id: String, _ title: String) {
        guard let i = entries.firstIndex(where: { $0.str("id") == id }) else { return }
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        entries[i]["title"] = t
        if var spec = entries[i]["spec"] as? [String: Any] { spec["title"] = t; entries[i]["spec"] = spec }
        persist()
    }

    /// For 设置 › 卡片: everything but the spec, with the thumbnail inline (data URL) and whether it is on screen.
    func list(onScreen: Set<String>) -> [[String: Any]] {
        entries.map { e in
            let id = e.str("id") ?? ""
            var d: [String: Any] = [:]
            for k in ["id", "title", "kind", "savedAt", "created", "text", "pinned", "w", "h", "origin"] { if let v = e[k] { d[k] = v } }
            d["blocks"] = ((e["spec"] as? [String: Any])?["blocks"] as? [Any])?.count ?? 0
            d["onScreen"] = onScreen.contains("saved.\(id)") || live.contains { $0.value == id && onScreen.contains($0.key) }
            if let data = try? Data(contentsOf: thumbURL(id)) { d["thumb"] = "data:image/jpeg;base64," + data.base64EncodedString() }
            return d
        }
    }

    /// A plugin's card set (docs/11 §5, genie-core `cards.preset_place`): each card becomes a saved card marked with
    /// the set's origin (plugin:<id>:<set>) and its key. A card the user already has from that set is left exactly as
    /// it is — their size, title, content and store win over a newer version of the plugin. → the entry ids, in order.
    func importPreset(origin: String, cards: [[String: Any]]) -> (ids: [String], added: Int) {
        var ids: [String] = [], added = 0
        let now = Date().timeIntervalSince1970
        for c in cards {
            guard let key = c.str("key"), var spec = c["spec"] as? [String: Any], JSONSerialization.isValidJSONObject(spec) else { continue }
            if let have = entries.first(where: { $0.str("origin") == origin && $0.str("presetKey") == key }), let id = have.str("id") {
                ids.append(id)
                continue
            }
            if spec["origin"] == nil { spec["origin"] = origin }
            let id = String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(10)).lowercased()
            let title = c.str("title") ?? spec.str("title") ?? ""
            var e: [String: Any] = ["id": id, "title": title, "kind": spec.str("kind") ?? "panel", "savedAt": now, "created": now,
                                    "spec": spec, "text": title, "pinned": c.bool("pinned") ?? false, "origin": origin, "presetKey": key]
            if let size = c.dict("size") {
                if let w = size.num("width") { e["w"] = w }
                if let h = size.num("height") { e["h"] = h }
            }
            entries.append(e)
            ids.append(id)
            added += 1
        }
        if added > 0 { persist() }
        return (ids, added)
    }

    /// Remove every saved card a plugin's card sets made (origin starting with `prefix`, e.g. "plugin:com.x:"); the
    /// user's own saved cards are never touched. → the removed entry ids.
    func removeOrigin(prefix: String) -> [String] {
        guard prefix.hasPrefix("plugin:") else { return [] }
        let gone = entries.filter { ($0.str("origin") ?? "").hasPrefix(prefix) }.compactMap { $0.str("id") }
        guard !gone.isEmpty else { return [] }
        entries.removeAll { ($0.str("origin") ?? "").hasPrefix(prefix) }
        for id in gone { try? FileManager.default.removeItem(at: thumbURL(id)) }
        live = live.filter { !gone.contains($0.value) }
        persist()
        return gone
    }

    /// The card as it was saved, for putting back: spec, size, pinned.
    func restorable(_ id: String) -> (spec: [String: Any], size: CGSize?, pinned: Bool)? {
        guard let e = entry(id), let spec = e["spec"] as? [String: Any] else { return nil }
        let w = (e["w"] as? NSNumber)?.doubleValue ?? 0, h = (e["h"] as? NSNumber)?.doubleValue ?? 0
        return (spec, (w > 0 || h > 0) ? CGSize(width: w, height: h) : nil, (e["pinned"] as? Bool) ?? false)
    }

    /// A picture of the card (its body, without the feather), laid on a plain card colour: the glass is the window's
    /// own material, not part of the page, so the snapshot alone would be text on nothing. ≤ 560 px wide, JPEG.
    static func thumbnail(_ p: GlassPanel, done: @escaping (Data?) -> Void) {
        let web = p.web
        let f = p.feather
        let rect = web.bounds.insetBy(dx: f, dy: f)
        guard rect.width > 20, rect.height > 20, p.isVisible else { done(nil); return }
        let cfg = WKSnapshotConfiguration()
        cfg.rect = rect
        cfg.snapshotWidth = NSNumber(value: Double(min(rect.width, 560)))
        let dark = p.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        web.takeSnapshot(with: cfg) { img, _ in
            guard let img, let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else { done(nil); return }
            let w = cg.width, h = cg.height
            guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { done(nil); return }
            ctx.setFillColor(dark ? CGColor(srgbRed: 0.105, green: 0.11, blue: 0.135, alpha: 1)
                                  : CGColor(srgbRed: 0.955, green: 0.955, blue: 0.965, alpha: 1))
            ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
            ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
            guard let out = ctx.makeImage() else { done(nil); return }
            let rep = NSBitmapImageRep(cgImage: out)
            done(rep.representation(using: .jpeg, properties: [.compressionFactor: 0.82]))
        }
    }
}
