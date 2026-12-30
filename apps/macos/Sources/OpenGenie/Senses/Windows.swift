import AppKit
import ApplicationServices

struct WinInfo {
    var id: CGWindowID
    var pid: pid_t
    var app: String
    var bundleId: String?
    var title: String
    var frame: CGRect
    var layer: Int
    var index: Int   // z-order, 0 = frontmost

    var json: [String: Any] {
        var d: [String: Any] = ["win": Int(id), "pid": Int(pid), "app": app, "title": title,
                                "frame": frame.jsonArray, "z": index]
        if let b = bundleId { d["bundle"] = b }
        return d
    }
    var displayName: String { title.isEmpty ? app : "\(app) · \(title)" }
}

enum Windows {
    static let ownPid = ProcessInfo.processInfo.processIdentifier

    /// CGWindowListCreateDescriptionFromArray wants raw CGWindowID values, not CFNumbers.
    private static func describe(_ id: CGWindowID) -> [[String: Any]]? {
        var values: [UnsafeRawPointer?] = [UnsafeRawPointer(bitPattern: UInt(id))]
        guard let arr = CFArrayCreate(kCFAllocatorDefault, &values, 1, nil) else { return nil }
        return CGWindowListCreateDescriptionFromArray(arr) as? [[String: Any]]
    }

    /// On-screen, normal-layer windows of other apps, front to back.
    static func list(includeAll: Bool = false, titles: Bool = true) -> [WinInfo] {
        guard let raw = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return [] }
        var out: [WinInfo] = []
        for w in raw {
            let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value ?? 0
            let layer = (w[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
            guard pid != ownPid, includeAll || layer == 0 else { continue }
            guard let bd = w[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: bd as CFDictionary),
                  rect.width >= 60, rect.height >= 40 else { continue }
            let alpha = (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1
            guard alpha > 0.05 else { continue }
            let id = (w[kCGWindowNumber as String] as? NSNumber)?.uint32Value ?? 0
            let app = (w[kCGWindowOwnerName as String] as? String) ?? ""
            var title = (w[kCGWindowName as String] as? String) ?? ""
            let runApp = NSRunningApplication(processIdentifier: pid)
            if titles, title.isEmpty, let axw = axWindow(pid: pid, frame: rect) { title = AX.string(axw, kAXTitleAttribute) ?? "" }
            out.append(WinInfo(id: id, pid: pid, app: runApp?.localizedName ?? app, bundleId: runApp?.bundleIdentifier,
                               title: title, frame: rect, layer: layer, index: out.count))
        }
        return out
    }

    static func info(_ id: CGWindowID) -> WinInfo? {
        guard let arr = describe(id),
              let w = arr.first,
              let bd = w[kCGWindowBounds as String] as? NSDictionary,
              let rect = CGRect(dictionaryRepresentation: bd as CFDictionary) else { return nil }
        let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value ?? 0
        let app = NSRunningApplication(processIdentifier: pid)
        var title = (w[kCGWindowName as String] as? String) ?? ""
        if title.isEmpty, let axw = axWindow(pid: pid, frame: rect) { title = AX.string(axw, kAXTitleAttribute) ?? "" }
        return WinInfo(id: id, pid: pid, app: app?.localizedName ?? ((w[kCGWindowOwnerName as String] as? String) ?? ""),
                       bundleId: app?.bundleIdentifier, title: title, frame: rect,
                       layer: (w[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0, index: 0)
    }

    static func frame(of id: CGWindowID) -> CGRect? {
        guard let arr = describe(id),
              let bd = arr.first?[kCGWindowBounds as String] as? NSDictionary else { return nil }
        let onscreen = (arr.first?[kCGWindowIsOnscreen as String] as? NSNumber)?.boolValue ?? true
        guard onscreen else { return nil }
        return CGRect(dictionaryRepresentation: bd as CFDictionary)
    }

    /// The AX window matching a CG window (same pid, closest frame).
    static func axWindow(pid: pid_t, frame: CGRect) -> AXUIElement? {
        let wins = AX.windows(pid: pid)
        return wins.min { a, b in
            let fa = AX.frame(a) ?? .zero, fb = AX.frame(b) ?? .zero
            return score(fa, frame) < score(fb, frame)
        }.flatMap { w in score(AX.frame(w) ?? .zero, frame) < 80 ? w : nil }
    }
    static func axWindow(_ id: CGWindowID) -> AXUIElement? {
        guard let i = info(id) else { return nil }
        return axWindow(pid: i.pid, frame: i.frame)
    }
    /// CG can publish a title during the opening animation, before the AX frame settles.
    /// Use title as well as geometry when several documents share a process and origin.
    static func layoutWindow(_ info: WinInfo) -> AXUIElement? {
        guard frame(of: info.id) == info.frame else { return nil }
        let matching = AX.windows(pid: info.pid).filter { w in
            guard let f = AX.frame(w), score(f, info.frame) < 8 else { return false }
            let title = AX.string(w, kAXTitleAttribute) ?? ""
            // Preview decorates AXTitle (e.g. “example.pdf – 1 page”), while
            // CGWindowName and AXDocument expose just the document name.
            if let file = AX.fileName(w, attribute: kAXDocumentAttribute) {
                return info.title == file || info.title == (file as NSString).deletingPathExtension || info.title == title
            }
            return !info.title.isEmpty && title == info.title
        }
        return matching.count == 1 ? matching.first : nil
    }
    private static func score(_ a: CGRect, _ b: CGRect) -> CGFloat {
        abs(a.minX - b.minX) + abs(a.minY - b.minY) + abs(a.width - b.width) + abs(a.height - b.height)
    }

    /// Topmost window under a point.
    static func window(at p: CGPoint, titles: Bool = false) -> WinInfo? {
        guard var w = list(titles: false).first(where: { $0.frame.contains(p) }) else { return nil }
        if titles, w.title.isEmpty, let axw = axWindow(pid: w.pid, frame: w.frame) { w.title = AX.string(axw, kAXTitleAttribute) ?? "" }
        return w
    }

    /// The CG window that contains an AX element.
    static func windowId(for el: AXUIElement) -> CGWindowID? {
        guard let w = AX.window(of: el), let f = AX.frame(w) else { return nil }
        let pid = AX.pid(el)
        return list(titles: false).filter { $0.pid == pid }.min { score($0.frame, f) < score($1.frame, f) }?.id
    }

    static func frontmost() -> [String: Any] {
        var d: [String: Any] = [:]
        if let app = NSWorkspace.shared.frontmostApplication {
            d["app"] = app.localizedName ?? ""
            d["bundle"] = app.bundleIdentifier ?? ""
            d["pid"] = Int(app.processIdentifier)
            if let w = list(titles: false).first(where: { $0.pid == app.processIdentifier }), let full = info(w.id) { var j = full.json; j["z"] = 0; d["window"] = j }
        }
        if let f = AX.focusedElement() { d["focused"] = AX.describe(f) }
        if let c = AX.caretRect() { d["caret"] = c.jsonArray }
        if let s = AX.selectedText(), !s.isEmpty { d["selection"] = String(s.prefix(2000)) }
        return d
    }
}

/// Finds applications by display name (localized), bundle id or path.
enum AppFinder {
    private static var index: [String: URL]?

    static func url(for query: String, exact: Bool = false) -> URL? {
        let q = query.trimmingCharacters(in: .whitespaces)
        if exact && (q.isEmpty || q.contains("/")) { return nil }
        if q.hasPrefix("/"), FileManager.default.fileExists(atPath: q) { return URL(fileURLWithPath: q) }
        if q.contains("."), let u = NSWorkspace.shared.urlForApplication(withBundleIdentifier: q) { return u }
        let idx = buildIndex()
        let key = q.lowercased().replacingOccurrences(of: ".app", with: "")
        if let u = idx[key] { return u }
        if exact { return nil }
        return idx.first { $0.key.contains(key) || key.contains($0.key) && $0.key.count >= 2 }?.value
    }

    private static func buildIndex() -> [String: URL] {
        if let i = index { return i }
        var out: [String: URL] = [:]
        let fm = FileManager.default
        let dirs = ["/Applications", "/System/Applications", "/System/Applications/Utilities",
                    "/Applications/Utilities", fm.homeDirectoryForCurrentUser.appendingPathComponent("Applications").path,
                    "/System/Library/CoreServices"]
        for d in dirs {
            guard let items = try? fm.contentsOfDirectory(atPath: d) else { continue }
            for item in items where item.hasSuffix(".app") {
                let url = URL(fileURLWithPath: d).appendingPathComponent(item)
                let base = (item as NSString).deletingPathExtension.lowercased()
                if out[base] == nil { out[base] = url }
                let display = fm.displayName(atPath: url.path).replacingOccurrences(of: ".app", with: "").lowercased()
                if out[display] == nil { out[display] = url }
                if let b = Bundle(url: url) {
                    for k in ["CFBundleDisplayName", "CFBundleName"] {
                        if let n = (b.localizedInfoDictionary?[k] ?? b.infoDictionary?[k]) as? String, out[n.lowercased()] == nil {
                            out[n.lowercased()] = url
                        }
                    }
                }
            }
        }
        index = out
        return out
    }
}
