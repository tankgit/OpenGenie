import AppKit
import ApplicationServices

/// Element handle table: `el_N` ↔ AXUIElement (06 §2.2).
final class AXRegistry {
    static let shared = AXRegistry()
    private var map: [String: (el: AXUIElement, used: Date)] = [:]
    private var counter = 0
    private let lock = NSLock()

    func register(_ el: AXUIElement) -> String {
        lock.lock(); defer { lock.unlock() }
        if let (k, _) = map.first(where: { CFEqual($0.value.el, el) }) { map[k]?.used = Date(); return k }
        counter += 1
        let k = "el_\(counter)"
        map[k] = (el, Date())
        if map.count > 4000 { gc() }
        return k
    }
    func get(_ k: String) -> AXUIElement? {
        lock.lock(); defer { lock.unlock() }
        guard let e = map[k] else { return nil }
        map[k]?.used = Date()
        return e.el
    }
    private func gc() {
        let cutoff = Date().addingTimeInterval(-600)
        map = map.filter { $0.value.used > cutoff }
    }
}

enum AX {
    static let system: AXUIElement = {
        let s = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(s, 0.8)
        return s
    }()

    static var trusted: Bool { AXIsProcessTrusted() }

    static func attr(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
        var v: CFTypeRef?
        return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
    }
    static func string(_ el: AXUIElement, _ name: String) -> String? {
        guard let v = attr(el, name) else { return nil }
        if let s = v as? String { return s }
        if let n = v as? NSNumber { return n.stringValue }
        return nil
    }
    static func bool(_ el: AXUIElement, _ name: String) -> Bool? { (attr(el, name) as? NSNumber)?.boolValue }
    static func element(_ el: AXUIElement, _ name: String) -> AXUIElement? {
        guard let v = attr(el, name), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
        return (v as! AXUIElement)
    }
    static func children(_ el: AXUIElement) -> [AXUIElement] {
        (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? []
    }

    static func frame(_ el: AXUIElement) -> CGRect? {
        guard let pv = attr(el, kAXPositionAttribute), let sv = attr(el, kAXSizeAttribute) else { return nil }
        var p = CGPoint.zero, s = CGSize.zero
        guard AXValueGetValue(pv as! AXValue, .cgPoint, &p), AXValueGetValue(sv as! AXValue, .cgSize, &s) else { return nil }
        return CGRect(origin: p, size: s)
    }

    @discardableResult
    static func setPosition(_ el: AXUIElement, _ p: CGPoint) -> Bool {
        var v = p
        guard let ax = AXValueCreate(.cgPoint, &v) else { return false }
        return AXUIElementSetAttributeValue(el, kAXPositionAttribute as CFString, ax) == .success
    }
    @discardableResult
    static func setSize(_ el: AXUIElement, _ s: CGSize) -> Bool {
        var v = s
        guard let ax = AXValueCreate(.cgSize, &v) else { return false }
        return AXUIElementSetAttributeValue(el, kAXSizeAttribute as CFString, ax) == .success
    }
    @discardableResult
    static func set(_ el: AXUIElement, _ name: String, _ value: CFTypeRef) -> Bool {
        AXUIElementSetAttributeValue(el, name as CFString, value) == .success
    }
    static func actions(_ el: AXUIElement) -> [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(el, &names) == .success else { return [] }
        return (names as? [String]) ?? []
    }
    @discardableResult
    static func perform(_ el: AXUIElement, _ action: String) -> Bool {
        AXUIElementPerformAction(el, action as CFString) == .success
    }

    static func element(at p: CGPoint) -> AXUIElement? {
        var el: AXUIElement?
        guard AXUIElementCopyElementAtPosition(system, Float(p.x), Float(p.y), &el) == .success else { return nil }
        return el
    }
    static func pid(_ el: AXUIElement) -> pid_t {
        var p: pid_t = 0; AXUIElementGetPid(el, &p); return p
    }
    static func app(_ pid: pid_t) -> AXUIElement {
        let a = AXUIElementCreateApplication(pid); AXUIElementSetMessagingTimeout(a, 0.8); return a
    }
    static func focusedApp() -> AXUIElement? { element(system, kAXFocusedApplicationAttribute) }
    static func focusedElement() -> AXUIElement? { element(system, kAXFocusedUIElementAttribute) }
    static func window(of el: AXUIElement) -> AXUIElement? {
        if string(el, kAXRoleAttribute) == kAXWindowRole { return el }
        if let w = element(el, kAXWindowAttribute) { return w }
        var cur: AXUIElement? = el
        for _ in 0..<40 {
            guard let c = cur else { break }
            if string(c, kAXRoleAttribute) == kAXWindowRole { return c }
            cur = element(c, kAXParentAttribute)
        }
        return nil
    }
    static func windows(pid: pid_t) -> [AXUIElement] { (attr(app(pid), kAXWindowsAttribute) as? [AXUIElement]) ?? [] }

    /// AX may keep returning a perfectly valid frame for a row far outside its scroller.
    /// Keep the clipping rectangles separate from the element's own bounds (for direction hints).
    static func viewport(of el: AXUIElement) -> CGRect? {
        guard let win = window(of: el), var clip = frame(win) else { return nil }
        if CFEqual(win, el) { return clip }
        var node = element(el, kAXParentAttribute)
        for _ in 0..<32 {
            guard let parent = node, !CFEqual(win, parent) else { break }
            if string(parent, kAXRoleAttribute) == kAXScrollAreaRole, let bounds = frame(parent) {
                clip = clip.intersection(bounds)
            }
            node = element(parent, kAXParentAttribute)
        }
        return clip
    }

    /// A text label inside a button and the button itself can both be valid hits.
    /// Two different rows in the same list are never equivalent.
    static func matchesHit(_ hit: AXUIElement, target: AXUIElement) -> Bool {
        func contains(_ outer: AXUIElement, _ inner: AXUIElement) -> Bool {
            var node: AXUIElement? = inner
            for _ in 0..<12 {
                guard let e = node else { break }
                if CFEqual(e, outer) { return true }
                if [kAXWindowRole, kAXScrollAreaRole, kAXTableRole, kAXOutlineRole, kAXListRole].contains(string(e, kAXRoleAttribute) ?? "") { break }
                node = element(e, kAXParentAttribute)
            }
            return false
        }
        return contains(target, hit) || contains(hit, target)
    }

    /// Bounds of the text caret in the focused element, if any.
    static func caretRect() -> CGRect? {
        guard let el = focusedElement(), let rv = attr(el, kAXSelectedTextRangeAttribute) else { return nil }
        var out: CFTypeRef?
        guard AXUIElementCopyParameterizedAttributeValue(el, kAXBoundsForRangeParameterizedAttribute as CFString, rv, &out) == .success,
              let o = out else { return nil }
        var r = CGRect.zero
        guard AXValueGetValue(o as! AXValue, .cgRect, &r), r.width < 4000 else { return nil }
        return r
    }

    static func selectedText() -> String? {
        guard let el = focusedElement() else { return nil }
        return string(el, kAXSelectedTextAttribute)
    }

    /// [location, length] of the element's text selection, if it exposes one.
    static func selectedRange(_ el: AXUIElement) -> [Int]? {
        guard let rv = attr(el, kAXSelectedTextRangeAttribute) else { return nil }
        var r = CFRange(location: 0, length: 0)
        guard AXValueGetValue(rv as! AXValue, .cfRange, &r), r.location >= 0, r.length >= 0 else { return nil }
        return [r.location, r.length]
    }

    /// Human-readable label for an element.
    static func label(_ el: AXUIElement) -> String {
        for k in [kAXTitleAttribute, kAXDescriptionAttribute, "AXLabel", kAXPlaceholderValueAttribute, kAXHelpAttribute] {
            if let s = string(el, k), !s.isEmpty { return s }
        }
        if let t = element(el, kAXTitleUIElementAttribute), let s = string(t, kAXValueAttribute), !s.isEmpty { return s }
        return ""
    }

    /// Only expose the final component, never the user's directory hierarchy or a web URL.
    static func fileName(_ element: AXUIElement, attribute: String) -> String? {
        guard let raw = attr(element, attribute) else { return nil }
        let url = (raw as? URL) ?? (raw as? String).flatMap { URL(string: $0) }
        guard let url, url.isFileURL, !url.lastPathComponent.isEmpty else { return nil }
        return url.lastPathComponent
    }

    static func describe(_ el: AXUIElement, register: Bool = true) -> [String: Any] {
        var d: [String: Any] = [:]
        if register { d["el"] = AXRegistry.shared.register(el) }
        d["role"] = string(el, kAXRoleAttribute) ?? ""
        if let s = string(el, kAXSubroleAttribute) { d["subrole"] = s }
        let l = label(el); if !l.isEmpty { d["label"] = l }
        if let v = string(el, kAXValueAttribute), !v.isEmpty { d["value"] = String(v.prefix(300)) }
        if let f = frame(el) { d["frame"] = f.jsonArray }
        if bool(el, kAXFocusedAttribute) == true { d["focused"] = true }
        if bool(el, kAXEnabledAttribute) == false { d["enabled"] = false }
        let acts = actions(el).filter { $0 != "AXShowMenu" && $0 != "AXScrollToVisible" }
        if !acts.isEmpty { d["actions"] = acts }
        d["pid"] = Int(pid(el))
        return d
    }

    static let interestingRoles: Set<String> = [
        "AXButton", "AXTextField", "AXTextArea", "AXLink", "AXMenuItem", "AXMenuButton", "AXPopUpButton",
        "AXCheckBox", "AXRadioButton", "AXTab", "AXTabGroup", "AXCell", "AXRow", "AXComboBox", "AXSlider",
        "AXImage", "AXStaticText", "AXSearchField", "AXDisclosureTriangle", "AXIncrementor", "AXMenuBarItem",
        "AXToolbar", "AXHeading", "AXWebArea", "AXSwitch", "AXSegmentedControl",
    ]

    /// Compact text dump of the interesting part of a subtree (06 §2.3).
    static func tree(_ root: AXUIElement, maxNodes: Int = 150, maxDepth: Int = 24, viewport: CGRect? = nil) -> [String] {
        var lines: [String] = []
        var queue: [(AXUIElement, Int, CGRect?)] = [(root, 0, viewport)]
        var visited = 0
        while !queue.isEmpty && lines.count < maxNodes && visited < 4000 {
            let (el, depth, clip) = queue.removeFirst()
            visited += 1
            let role = string(el, kAXRoleAttribute) ?? ""
            let bounds = clip == nil ? nil : frame(el)
            if let clip, let bounds, !bounds.isEmpty, !clip.intersects(bounds) { continue }
            if interestingRoles.contains(role) {
                let l = label(el)
                let v = string(el, kAXValueAttribute) ?? ""
                let hasText = !l.isEmpty || (!v.isEmpty && role != "AXCell" && role != "AXRow")
                if hasText || ["AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXCheckBox"].contains(role) {
                    var line = "[\(AXRegistry.shared.register(el))] \(role)"
                    if !l.isEmpty { line += " \"\(l.prefix(80))\"" }
                    if !v.isEmpty && v != l { line += " value=\"\(v.prefix(80).replacingOccurrences(of: "\n", with: " "))\"" }
                    if let f = bounds ?? frame(el) { line += String(format: " (%.0f,%.0f %.0f×%.0f)", f.minX, f.minY, f.width, f.height) }
                    if bool(el, kAXFocusedAttribute) == true { line += " focused" }
                    if bool(el, kAXEnabledAttribute) == false { line += " disabled" }
                    lines.append(line)
                }
            }
            if depth < maxDepth {
                var visible: [AXUIElement]?
                var childClip = clip
                if let clip {
                    if role == kAXScrollAreaRole, let bounds, !bounds.isEmpty { childClip = clip.intersection(bounds) }
                    if role == kAXOutlineRole || role == kAXTableRole {
                        visible = attr(el, kAXVisibleRowsAttribute) as? [AXUIElement]
                    } else if role == kAXListRole {
                        visible = attr(el, kAXVisibleChildrenAttribute) as? [AXUIElement]
                    }
                }
                for c in visible ?? children(el) { queue.append((c, depth + 1, childClip)) }
            }
        }
        return lines
    }
}
