import AppKit

/// "What are we pointing at" — shared by Brain, Core and App (06 §2.2).
enum Target {
    case window(CGWindowID)
    case element(String)
    case rect(CGRect)
    case point(CGPoint)
    case card(String)
    case focused
    case caret
    case pointer

    static func parse(_ any: Any?) -> Target? {
        if let s = any as? String {
            if s.hasPrefix("el_") { return .element(s) }
            if s.hasPrefix("c_") { return .card(s) }
            if s == "focused" { return .focused }
            if s == "caret" { return .caret }
            if s == "pointer" { return .pointer }
            if let n = UInt32(s.replacingOccurrences(of: "win_", with: "")) { return .window(n) }
            return nil
        }
        guard let d = any as? [String: Any] else { return nil }
        if let w = d.int("win") { return .window(CGWindowID(w)) }
        if let e = d.str("el") { return .element(e) }
        if let r = CGRect(json: d["rect"]) { return .rect(r) }
        if let p = CGPoint(json: d["point"]) { return .point(p) }
        if let c = d.str("card") { return .card(c) }
        if d.bool("focused") == true { return .focused }
        if d.bool("caret") == true { return .caret }
        if d.bool("pointer") == true { return .pointer }
        return nil
    }

    var json: [String: Any] {
        switch self {
        case .window(let w): return ["win": Int(w)]
        case .element(let e): return ["el": e]
        case .rect(let r): return ["rect": r.jsonArray]
        case .point(let p): return ["point": p.jsonArray]
        case .card(let c): return ["card": c]
        case .focused: return ["focused": true]
        case .caret: return ["caret": true]
        case .pointer: return ["pointer": true]
        }
    }

    /// Whether the resolved rect can change over time (needs tracking).
    var isDynamic: Bool {
        switch self { case .rect, .point: return false; default: return true }
    }

    /// Current rectangle in global points. Points resolve to a zero-size rect. May touch AX (call off-main when possible).
    func resolve() -> CGRect? {
        switch self {
        case .window(let id): return Windows.frame(of: id)
        case .element(let h): return AXRegistry.shared.get(h).flatMap { AX.frame($0) }
        case .rect(let r): return r
        case .point(let p): return CGRect(origin: p, size: .zero)
        case .card(let c): return onMainSync { Cards.shared.frame(of: c) }
        case .focused: return AX.focusedElement().flatMap { AX.frame($0) }
        case .caret: return AX.caretRect()
        case .pointer: return CGRect(origin: CGEvent(source: nil)?.location ?? Geo.mouse(), size: .zero)
        }
    }

    /// The point to act on (center of the rect).
    func resolvePoint() -> CGPoint? {
        guard let r = resolve() else { return nil }
        return r.center
    }
}
