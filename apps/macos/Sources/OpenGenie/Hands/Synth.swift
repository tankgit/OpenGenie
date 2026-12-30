import AppKit
import Carbon.HIToolbox

/// Low-level synthetic input. Every event carries a marker so we can tell it apart from the user's hand (06 §3.1).
enum Synth {
    static let marker: Int64 = 0x47454E49   // 'GENI'
    static let source: CGEventSource? = {
        let s = CGEventSource(stateID: .hidSystemState)
        s?.localEventsSuppressionInterval = 0
        return s
    }()

    static func isSynthetic(_ e: CGEvent?) -> Bool { e?.getIntegerValueField(.eventSourceUserData) == marker }

    static func post(_ e: CGEvent?) {
        guard let e else { return }
        e.setIntegerValueField(.eventSourceUserData, value: marker)
        e.post(tap: .cghidEventTap)
    }

    static var cursor: CGPoint { CGEvent(source: nil)?.location ?? Geo.mouse() }

    // MARK: Mouse

    static func move(to p: CGPoint, dragging button: CGMouseButton? = nil, flags: CGEventFlags = []) {
        let type: CGEventType
        switch button {
        case .some(.left): type = .leftMouseDragged
        case .some(.right): type = .rightMouseDragged
        case .some: type = .otherMouseDragged
        case .none: type = .mouseMoved
        }
        let e = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: p, mouseButton: button ?? .left)
        e?.flags = flags
        post(e)
    }

    static func button(_ down: Bool, at p: CGPoint, button: CGMouseButton = .left, clickState: Int64 = 1, flags: CGEventFlags = []) {
        let type: CGEventType
        switch button {
        case .left: type = down ? .leftMouseDown : .leftMouseUp
        case .right: type = down ? .rightMouseDown : .rightMouseUp
        default: type = down ? .otherMouseDown : .otherMouseUp
        }
        let e = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: p, mouseButton: button)
        e?.setIntegerValueField(.mouseEventClickState, value: clickState)
        e?.flags = flags
        post(e)
    }

    static func scroll(dx: Int32, dy: Int32) {
        let e = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0)
        post(e)
    }

    // MARK: Keyboard

    static func key(_ code: CGKeyCode, down: Bool, flags: CGEventFlags = []) {
        let e = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down)
        e?.flags = flags
        post(e)
    }

    /// Types one grapheme as a Unicode string (bypasses the input method; works for CJK).
    static func unicode(_ s: String) {
        var chars = Array(s.utf16)
        let d = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true)
        d?.flags = []
        d?.keyboardSetUnicodeString(stringLength: chars.count, unicodeString: &chars)
        post(d)
        let u = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false)
        u?.flags = []
        u?.keyboardSetUnicodeString(stringLength: chars.count, unicodeString: &chars)
        post(u)
    }

    static let keyCodes: [String: Int] = [
        "a": kVK_ANSI_A, "b": kVK_ANSI_B, "c": kVK_ANSI_C, "d": kVK_ANSI_D, "e": kVK_ANSI_E, "f": kVK_ANSI_F,
        "g": kVK_ANSI_G, "h": kVK_ANSI_H, "i": kVK_ANSI_I, "j": kVK_ANSI_J, "k": kVK_ANSI_K, "l": kVK_ANSI_L,
        "m": kVK_ANSI_M, "n": kVK_ANSI_N, "o": kVK_ANSI_O, "p": kVK_ANSI_P, "q": kVK_ANSI_Q, "r": kVK_ANSI_R,
        "s": kVK_ANSI_S, "t": kVK_ANSI_T, "u": kVK_ANSI_U, "v": kVK_ANSI_V, "w": kVK_ANSI_W, "x": kVK_ANSI_X,
        "y": kVK_ANSI_Y, "z": kVK_ANSI_Z,
        "0": kVK_ANSI_0, "1": kVK_ANSI_1, "2": kVK_ANSI_2, "3": kVK_ANSI_3, "4": kVK_ANSI_4,
        "5": kVK_ANSI_5, "6": kVK_ANSI_6, "7": kVK_ANSI_7, "8": kVK_ANSI_8, "9": kVK_ANSI_9,
        "-": kVK_ANSI_Minus, "=": kVK_ANSI_Equal, "[": kVK_ANSI_LeftBracket, "]": kVK_ANSI_RightBracket,
        ";": kVK_ANSI_Semicolon, "'": kVK_ANSI_Quote, ",": kVK_ANSI_Comma, ".": kVK_ANSI_Period,
        "/": kVK_ANSI_Slash, "\\": kVK_ANSI_Backslash, "`": kVK_ANSI_Grave,
        "return": kVK_Return, "enter": kVK_Return, "tab": kVK_Tab, "space": kVK_Space,
        "delete": kVK_Delete, "backspace": kVK_Delete, "forwarddelete": kVK_ForwardDelete,
        "esc": kVK_Escape, "escape": kVK_Escape,
        "left": kVK_LeftArrow, "right": kVK_RightArrow, "up": kVK_UpArrow, "down": kVK_DownArrow,
        "home": kVK_Home, "end": kVK_End, "pageup": kVK_PageUp, "pagedown": kVK_PageDown,
        "f1": kVK_F1, "f2": kVK_F2, "f3": kVK_F3, "f4": kVK_F4, "f5": kVK_F5, "f6": kVK_F6,
        "f7": kVK_F7, "f8": kVK_F8, "f9": kVK_F9, "f10": kVK_F10, "f11": kVK_F11, "f12": kVK_F12,
    ]

    struct Combo { var code: CGKeyCode; var flags: CGEventFlags; var modifierCodes: [CGKeyCode] }

    static func parse(_ combo: String) -> Combo? {
        var flags: CGEventFlags = []
        var mods: [CGKeyCode] = []
        var keyName: String?
        for raw in combo.lowercased().split(separator: "+") {
            let t = raw.trimmingCharacters(in: .whitespaces)
            switch t {
            case "cmd", "command", "⌘", "meta", "super": flags.insert(.maskCommand); mods.append(CGKeyCode(kVK_Command))
            case "shift", "⇧": flags.insert(.maskShift); mods.append(CGKeyCode(kVK_Shift))
            case "alt", "opt", "option", "⌥": flags.insert(.maskAlternate); mods.append(CGKeyCode(kVK_Option))
            case "ctrl", "control", "⌃": flags.insert(.maskControl); mods.append(CGKeyCode(kVK_Control))
            case "fn": flags.insert(.maskSecondaryFn)
            default: keyName = t
            }
        }
        guard let k = keyName, let code = keyCodes[k] else { return nil }
        return Combo(code: CGKeyCode(code), flags: flags, modifierCodes: mods)
    }

    /// Whether macOS secure input is on (a password field has focus somewhere).
    static var secureInputActive: Bool { IsSecureEventInputEnabled() }
}
