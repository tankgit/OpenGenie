import AppKit
import ApplicationServices

/// Only the opt-in core sends act.skydive.*. Never use the pasteboard, activate a window or post globally here.
enum BackgroundHands {
    static func run(_ method: String, _ p: [String: Any], check: () throws -> Void) throws -> [String: Any] {
        try check()
        if method == "act.skydive.open" { return try open(p) }
        var el: AXUIElement?
        var handle: String?
        var pid: pid_t = 0
        if let raw = p["target"] {
            guard case .element(let h)? = Target.parse(raw), let e = AXRegistry.shared.get(h),
                  AX.bool(e, kAXEnabledAttribute) != false else { throw HandsError.stale("AX target") }
            el = e; handle = h; pid = AX.pid(e)
            if let expected = p.int("pid"), expected != Int(pid) { throw HandsError.stale("target pid changed") }
        } else if let n = p.int("pid"), let id = pid_t(exactly: n), id > 0 {
            pid = id
        }
        guard pid > 0, let app = NSRunningApplication(processIdentifier: pid), !app.isTerminated else {
            throw HandsError.stale("target app")
        }
        let ax = AX.app(pid)
        func focused() -> AXUIElement? { AX.element(ax, kAXFocusedUIElementAttribute) }
        func isFocused(_ e: AXUIElement) -> Bool { focused().map { CFEqual(e, $0) } ?? false }
        func writable(_ e: AXUIElement) -> Bool {
            !Synth.secureInputActive && AX.string(e, kAXSubroleAttribute) != "AXSecureTextField"
                && AX.bool(e, "AXProtectedContent") != true
        }
        try check()
        if let e = el { showTarget(e, handle: handle) }
        switch method {
        case "act.skydive.new_note", "act.skydive.pictures":
            let note = method == "act.skydive.new_note"
            guard app.bundleIdentifier == (note ? "com.apple.Notes" : "com.apple.finder"),
                  let win = p.int("win"), let id = CGWindowID(exactly: win), let expected = Windows.axWindow(id),
                  let combo = Synth.parse(note ? "cmd+n" : "cmd+shift+g"), !Synth.secureInputActive else {
                throw HandsError.stale("application window")
            }
            func current() -> Bool {
                app.isActive && !app.isTerminated && !Synth.secureInputActive &&
                    AX.element(ax, kAXFocusedWindowAttribute).map { CFEqual($0, expected) } == true
            }
            let text = note ? (p.str("text") ?? "") : "~/Pictures"
            guard current(), !text.isEmpty, text.utf16.count <= 1500,
                  !text.unicodeScalars.contains(where: { $0 != "\n" && CharacterSet.controlCharacters.contains($0) }),
                  AX.children(expected).allSatisfy({ AX.string($0, kAXRoleAttribute) != "AXSheet" }) else {
                throw HandsError.bad("invalid destination")
            }
            let old = focused()
            let wasEmpty = old.map { AX.string($0, kAXValueAttribute) == "" } ?? false
            try post(pid, code: combo.code, flags: combo.flags)
            for _ in 0..<30 {
                Thread.sleep(forTimeInterval: 0.05)
                try check()
                guard app.isActive, !Synth.secureInputActive, let e = focused(), writable(e), AX.pid(e) == pid,
                      let role = AX.string(e, kAXRoleAttribute) else { continue }
                if note {
                    guard current(), role == "AXTextArea", AX.window(of: e).map({ CFEqual($0, expected) }) == true,
                          AX.string(e, kAXValueAttribute) == "", AX.children(e).isEmpty,
                          !(wasEmpty && old.map { CFEqual(e, $0) } == true) else { continue }
                } else {
                    guard ["AXTextField", "AXComboBox", "AXSearchField"].contains(role),
                          let sheet = AX.children(expected).first(where: { AX.string($0, kAXRoleAttribute) == "AXSheet" }),
                          let frame = AX.frame(e), AX.frame(sheet)?.contains(frame) == true else { continue }
                }
                try check()
                guard app.isActive, isFocused(e), !note || AX.string(e, kAXValueAttribute) == "",
                      AX.set(e, kAXValueAttribute, text as CFString) else { throw HandsError.stale("editable destination") }
                Thread.sleep(forTimeInterval: 0.12)
                try check()
                guard app.isActive, isFocused(e), AX.string(e, kAXValueAttribute) == text else {
                    throw HandsError.stale("text readback")
                }
                if note {
                    return ["ok": true, "verified": true, "editor": AXRegistry.shared.register(e)]
                }
                guard let enter = Synth.parse("return") else { throw HandsError.bad("return") }
                try post(pid, code: enter.code, flags: enter.flags)
                for _ in 0..<25 {
                    try check()
                    Thread.sleep(forTimeInterval: 0.06)
                    if current(), ["Pictures", "图片"].contains(AX.string(expected, kAXTitleAttribute) ?? ""),
                       AX.children(expected).allSatisfy({ AX.string($0, kAXRoleAttribute) != "AXSheet" }) {
                        return ["ok": true, "verified": true]
                    }
                }
                break
            }
            throw HandsError.stale("destination not verified")
        case "act.skydive.press":
            guard let e = el else { throw HandsError.stale() }
            let role = AX.string(e, kAXRoleAttribute) ?? ""
            if p.bool("focus") == true || ["AXTextField", "AXTextArea", "AXSearchField"].contains(role) {
                guard writable(e), isFocused(e) || AX.set(e, kAXFocusedAttribute, kCFBooleanTrue) else {
                    throw HandsError.stale("focus")
                }
                return ["ok": true, "via": "ax-focus", "verified": isFocused(e)]
            }
            let previous = AX.string(e, kAXValueAttribute)
            guard AX.actions(e).contains(kAXPressAction) else {
                throw HandsError(code: "ax_press_unsupported", message: "Control does not expose AXPress")
            }
            guard AX.perform(e, kAXPressAction) else {
                throw HandsError(code: "ax_press_failed", message: "AXPress failed; no global fallback")
            }
            Thread.sleep(forTimeInterval: 0.055)
            if ["AXCheckBox", "AXRadioButton"].contains(role), let previous {
                return ["ok": true, "via": "ax", "verified": AX.string(e, kAXValueAttribute).map { $0 != previous } ?? false]
            }
            return ["ok": true, "via": "ax"] // caller compares the target state before/after
        case "act.skydive.key":
            guard let combo = p.str("combo"), let c = Synth.parse(combo), !Synth.secureInputActive,
                  let f = focused(), writable(f), el.map(isFocused) ?? true else {
                throw HandsError.bad("no safe focused keyboard target")
            }
            if let r = el.flatMap(AX.frame) {
                onMainSync { Stage.shared.keycap(combo, near: r.center); Stage.shared.setMode(.working) }
            }
            for _ in 0..<min(40, max(1, p.int("repeat") ?? 1)) {
                try check()
                guard !app.isTerminated, isFocused(f) else { throw HandsError.stale("keyboard focus") }
                if let win = p.int("win") {
                    guard app.bundleIdentifier == "com.apple.finder", app.isActive,
                          let id = CGWindowID(exactly: win), let expected = Windows.axWindow(id),
                          let active = AX.element(ax, kAXFocusedWindowAttribute), CFEqual(active, expected),
                          let owner = AX.window(of: f), CFEqual(owner, expected) else {
                        throw HandsError.stale("Finder window changed")
                    }
                }
                try post(pid, code: c.code, flags: c.flags)
            }
            Thread.sleep(forTimeInterval: 0.055)
            if combo.lowercased() == "cmd+a" {
                guard isFocused(f), let value = AX.string(f, kAXValueAttribute), !value.isEmpty,
                      AX.string(f, kAXSelectedTextAttribute) == value else {
                    throw HandsError(code: "not_verified", message: "Cmd+A did not select the target text")
                }
                return ["ok": true, "via": "pid", "verified": true]
            }
            return ["ok": true, "via": "pid"]
        case "act.skydive.set_value", "act.skydive.type":
            guard let text = p.str("text"), let e = el ?? focused(), writable(e),
                  let old = AX.string(e, kAXValueAttribute),
                  ["AXTextField", "AXSearchField", "AXTextArea", "AXComboBox"].contains(AX.string(e, kAXRoleAttribute) ?? "")
            else { throw HandsError.bad("no safe editable AX target") }
            guard !text.isEmpty, !text.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains) else {
                throw HandsError.bad("text contains control characters")
            }
            let replace = method == "act.skydive.set_value"
            let range = selection(e, length: (old as NSString).length)
            let expected = replace ? text : (old as NSString).replacingCharacters(in: range, with: text)
            try check()
            var via = "ax-value"
            var settable = DarwinBoolean(false)
            if AXUIElementIsAttributeSettable(e, kAXValueAttribute as CFString, &settable) == .success && settable.boolValue {
                guard AX.set(e, kAXValueAttribute, expected as CFString) else { throw HandsError.stale("AX value") }
                var caret = CFRange(location: (replace ? 0 : range.location) + text.utf16.count, length: 0)
                if let v = AXValueCreate(.cfRange, &caret) { AX.set(e, kAXSelectedTextRangeAttribute, v) }
            } else {
                // Never send keys to a different responder; don't replace arbitrary text with Cmd+A.
                guard isFocused(e), !replace || old.isEmpty || range.length == old.utf16.count else {
                    throw HandsError.bad("not settable; no matching selection")
                }
                via = "pid-unicode"
                for ch in text {
                    try check()
                    guard !app.isTerminated, writable(e), isFocused(e) else { throw HandsError.stale("typing focus") }
                    try post(pid, code: 0, flags: [], text: String(ch))
                }
            }
            for _ in 0..<6 {
                try check()
                if AX.string(e, kAXValueAttribute) == expected { return ["ok": true, "via": via, "verified": true] }
                Thread.sleep(forTimeInterval: 0.025)
            }
            throw HandsError(code: "not_verified", message: "AX text readback differs")
        default: throw HandsError.bad("unsupported background action")
        }
    }

    private static func showTarget(_ e: AXUIElement, handle: String?) {
        guard let rect = AX.frame(e), rect.width > 2, rect.height > 2 else { return }
        let target = handle.map(Target.element) ?? Target.rect(rect)
        onMainSync {
            Stage.shared.frame("act-bg", target: target, rect: rect, style: .element, hue: Hue.tide, ttl: 1.6)
            Stage.shared.hand(at: rect.center, hue: Hue.tide)
            Stage.shared.setMode(.working)
        }
    }

    private static func selection(_ e: AXUIElement, length: Int) -> NSRange {
        var r = CFRange()
        if let v = AX.attr(e, kAXSelectedTextRangeAttribute), CFGetTypeID(v) == AXValueGetTypeID(),
           AXValueGetValue(v as! AXValue, .cfRange, &r), r.location >= 0, r.length >= 0,
           r.location <= length, r.length <= length - r.location {
            return NSRange(location: r.location, length: r.length)
        }
        return NSRange(location: length, length: 0)
    }

    static func post(_ pid: pid_t, code: CGKeyCode, flags: CGEventFlags, text: String? = nil) throws {
        guard pid > 0, let down = CGEvent(keyboardEventSource: Synth.source, virtualKey: code, keyDown: true),
              let up = CGEvent(keyboardEventSource: Synth.source, virtualKey: code, keyDown: false) else {
            throw HandsError.bad("cannot create targeted key pair")
        }
        if let text {
            var chars = Array(text.utf16)
            down.keyboardSetUnicodeString(stringLength: chars.count, unicodeString: &chars)
        }
        for event in [down, up] {
            event.flags = flags
            event.setIntegerValueField(.eventSourceUserData, value: Synth.marker)
            event.postToPid(pid)
        }
    }

    private static func open(_ p: [String: Any]) throws -> [String: Any] {
        let config = NSWorkspace.OpenConfiguration(); config.activates = false
        let sem = DispatchSemaphore(value: 0)
        var launched: NSRunningApplication?
        let completion: (NSRunningApplication?, Error?) -> Void = { app, _ in launched = app; sem.signal() }
        if let path = p.str("path") {
            let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
            guard FileManager.default.fileExists(atPath: url.path) else { throw HandsError.stale("path") }
            NSWorkspace.shared.open(url, configuration: config, completionHandler: completion)
        } else if let name = p.str("app"), let url = AppFinder.url(for: name) {
            NSWorkspace.shared.openApplication(at: url, configuration: config, completionHandler: completion)
        } else { throw HandsError.bad("expected app or path") }
        guard sem.wait(timeout: .now() + 6) == .success, let app = launched, !app.isTerminated else {
            throw HandsError.stale("background launch")
        }
        return ["ok": true, "verified": true, "pid": Int(app.processIdentifier), "via": "background-open"]
    }
}
