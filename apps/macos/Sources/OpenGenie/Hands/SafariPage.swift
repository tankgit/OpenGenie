import AppKit
import ApplicationServices

/// One explicit Safari request owns a new private window. No access to existing tabs,
/// arbitrary keys, clipboard, scripts, or a field selected by page text alone.
struct SafariPage {
    let pid: pid_t
    let window: AXUIElement
    let token: String
    let check: () throws -> Void

    private static func active(_ pid: pid_t) -> Bool {
        let front = NSWorkspace.shared.frontmostApplication
        return front?.bundleIdentifier == "com.apple.Safari" && front?.processIdentifier == pid
            && !Router.screenLocked && !Synth.secureInputActive
    }

    private func validate() throws {
        try check()
        guard Self.active(pid), let focused = AX.element(AX.app(pid), kAXFocusedWindowAttribute),
              CFEqual(focused, window), !AX.children(window).contains(where: { AX.string($0, kAXRoleAttribute) == kAXSheetRole })
        else { throw HandsError.cancelled }
    }

    /// A Genie overlay can be the system-wide AX hit even when the search
    /// button is visible. This route targets an AX element, never a global click.
    /// Only for our own overlay, confirm the hit in Safari's own hierarchy too.
    private func matches(_ target: AXUIElement, in bounds: CGRect) -> Bool {
        guard let owner = AX.window(of: target), CFEqual(owner, window) else { return false }
        for fraction in [0.5, 0.2, 0.8] {
            let point = CGPoint(x: bounds.minX + fraction * bounds.width, y: bounds.midY)
            guard let global = AX.element(at: point), Windows.window(at: point)?.pid == pid else { return false }
            if AX.pid(global) == pid { return AX.matchesHit(global, target: target) }
            guard AX.pid(global) == Windows.ownPid else { return false }
            var scoped: AXUIElement?
            if AXUIElementCopyElementAtPosition(AX.app(pid), Float(point.x), Float(point.y), &scoped) == .success,
               let scoped, AX.pid(scoped) == pid, AX.matchesHit(scoped, target: target) { return true }
        }
        return false
    }

    static func open(_ p: [String: Any], check: @escaping () throws -> Void) throws -> [String: Any] {
        guard let pid = p.int("pid").flatMap({ pid_t(exactly: $0) }), active(pid),
              let url = p.str("url"), let parsed = URL(string: url), ["https", "http"].contains(parsed.scheme),
              parsed.host != nil, parsed.user == nil, parsed.password == nil, url.count <= 2000,
              !url.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains),
              let menu = AX.element(AX.app(pid), kAXMenuBarAttribute),
              let command = AX.children(menu).prefix(5).flatMap(AX.children).flatMap(AX.children)
                .first(where: { AX.string($0, kAXIdentifierAttribute) == "NewPrivateWindow" }),
              AX.bool(command, kAXEnabledAttribute) == true else { throw HandsError.bad("Safari private window unavailable") }
        let old = AX.windows(pid: pid)
        try check()
        guard active(pid), AX.perform(command, kAXPressAction) else { throw HandsError.cancelled }
        var emptyField: AXUIElement?
        var stable = 0
        for _ in 0..<40 {
            Thread.sleep(forTimeInterval: 0.08)
            try check()
            guard active(pid), let w = AX.element(AX.app(pid), kAXFocusedWindowAttribute),
                  !old.contains(where: { CFEqual($0, w) }), let field = AX.element(AX.app(pid), kAXFocusedUIElementAttribute),
                  AX.string(field, kAXIdentifierAttribute) == "WEB_BROWSER_ADDRESS_AND_SEARCH_FIELD",
                  AX.window(of: field).map({ CFEqual($0, w) }) == true, AX.string(field, kAXValueAttribute) == ""
            else { stable = 0; continue }
            // During window creation Safari can replace the initially focused
            // field with its start page. Wait for stable identity before input.
            stable = emptyField.map({ CFEqual($0, field) }) == true ? stable + 1 : 1
            emptyField = field
            if stable < 5 { continue }
            let token = AXRegistry.shared.register(w)
            let page = SafariPage(pid: pid, window: w, token: token, check: check)
            try page.validate()
            guard AX.set(field, kAXValueAttribute, url as CFString), AX.string(field, kAXValueAttribute) == url,
                  AX.element(AX.app(pid), kAXFocusedUIElementAttribute).map({ CFEqual($0, field) }) == true
            else { throw HandsError(code: "not_verified", message: "Safari address changed") }
            try page.validate()
            try BackgroundHands.post(pid, code: 36, flags: [])
            return ["window": token, "pid": Int(pid), "dispatched": true]
        }
        throw HandsError(code: "not_verified", message: "No new Safari private window")
    }

    /// Only visit the rendered top-level web area of the pinned private window.
    private func area() throws -> (AXUIElement, URL) {
        try validate()
        var queue = [window], i = 0
        while i < min(queue.count, 300) {
            let node = queue[i]; i += 1
            let role = AX.string(node, kAXRoleAttribute)
            if role == "AXWebArea" {
                let raw = AX.attr(node, kAXURLAttribute)
                guard let url = (raw as? URL) ?? (raw as? String).flatMap({URL(string: $0)}),
                      ["http", "https"].contains(url.scheme), url.host != nil,
                      url.user == nil, url.password == nil else { continue }
                return (node, url)
            }
            if role != kAXToolbarRole { queue.append(contentsOf: AX.children(node).prefix(64)) }
        }
        throw HandsError(code: "loading", message: "Safari page loading")
    }

    func perform(_ p: [String: Any]) throws -> [String: Any] {
        let (root, url) = try area()
        let action = p.str("action")
        let viewport = AX.viewport(of: root) ?? .zero
        let searchLabels = ["search", "google search", "百度一下", "搜索", "搜尋", "搜索网页", "必应搜索"]
        var lines = [String](), headings = [String](), controls = [[String: Any]]()
        var targets = [String: AXUIElement]()
        var queue = [root], i = 0
        while i < min(queue.count, 550), lines.count < 140 {
            let node = queue[i]; i += 1
            let role = AX.string(node, kAXRoleAttribute) ?? ""
            if role == "AXWebArea" && !CFEqual(node, root) { continue }
            if role == kAXStaticTextRole {
                if let text = AX.string(node, kAXValueAttribute), !text.isEmpty { lines.append(String(text.prefix(280))) }
                continue
            }
            if role == "AXHeading" {
                let title = AX.label(node)
                if !title.isEmpty { headings.append(String(title.prefix(120))) }
            }
            if [kAXTextFieldRole, kAXTextAreaRole, kAXButtonRole, "AXSearchField"].contains(role) {
                let label = AX.label(node), sub = AX.string(node, kAXSubroleAttribute) ?? ""
                let button = role == kAXButtonRole
                let fieldID = AX.string(node, "AXDOMIdentifier") ?? ""
                let namedField = !button && ["www.baidu.com", "baidu.com"].contains(url.host) &&
                    ["kw", "chat-textarea"].contains(fieldID)
                guard sub != "AXSecureTextField", AX.bool(node, "AXProtectedContent") != true,
                      AX.bool(node, kAXEnabledAttribute) != false,
                      namedField || searchLabels.contains(label.lowercased()) || (!button && sub == "AXSearchField"),
                      let bounds = AX.frame(node), !bounds.isEmpty, viewport.contains(bounds.center) else { continue }
                let handle = AXRegistry.shared.register(node)
                targets[handle] = node
                controls.append(["selector": handle, "role": button ? "button" : "search", "label": button ? label : "搜索",
                                 "at": bounds.center.jsonArray])
                continue
            }
            queue.append(contentsOf: AX.children(node).prefix(100))
        }
        try validate()
        if action == "read" {
            return ["url": url.absoluteString, "title": AX.label(root), "text": String(lines.joined(separator:"\n").prefix(4000)),
                    "headings": Array(headings.prefix(18)), "controls": controls, "ready": !lines.isEmpty || !controls.isEmpty]
        }
        guard p.str("url") == url.absoluteString, let selector = p.str("selector"), let target = targets[selector],
              let bounds = AX.frame(target), matches(target, in: bounds),
              let role = controls.first(where: { $0.str("selector") == selector })?.str("role"),
              let text = p.str("text"), !text.isEmpty, text.count <= 120,
              !text.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
        else { throw HandsError.stale("Safari search control") }
        if action == "type" && role == "search" {
            guard controls.filter({ $0.str("role") == "search" }).count == 1,
                  AX.string(target, kAXValueAttribute) == "", AX.set(target, kAXFocusedAttribute, kCFBooleanTrue)
            else { throw HandsError.stale("Safari field not empty or ambiguous") }
            // AXValue alone can update the rendered text without updating the
            // web app's input state. Send one focused, PID-bound key sequence.
            Thread.sleep(forTimeInterval: 0.12)
            for character in text {
                try validate()
                guard AX.element(AX.app(pid), kAXFocusedUIElementAttribute).map({ CFEqual($0, target) }) == true,
                      AX.window(of: target).map({ CFEqual($0, window) }) == true,
                      AX.string(target, kAXSubroleAttribute) != "AXSecureTextField",
                      AX.bool(target, "AXProtectedContent") != true else { throw HandsError.cancelled }
                try BackgroundHands.post(pid, code: 0, flags: [], text: String(character))
                Thread.sleep(forTimeInterval: 0.018)
            }
            Thread.sleep(forTimeInterval: 0.08)
            try validate()
            guard AX.string(target, kAXValueAttribute) == text else { throw HandsError(code: "not_verified", message: "Safari text") }
            return ["verified": true, "can_enter": false]
        }
        guard action == "click", role == "button", let key = p.str("field"), let field = targets[key],
              AX.string(field, kAXValueAttribute) == text, controls.filter({ $0.str("role") == "search" }).count == 1,
              controls.filter({ $0.str("role") == "button" }).count == 1 else { throw HandsError.stale("Safari form") }
        try validate()
        guard AX.perform(target, kAXPressAction) else { throw HandsError(code: "not_verified", message: "Safari search") }
        return ["dispatched": true]
    }
}
