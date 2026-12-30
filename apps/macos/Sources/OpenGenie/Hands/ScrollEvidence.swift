import AppKit
import ApplicationServices

/// Read only the scroll area underneath the intended point. Scrolling a different pane
/// (or repainting the screen) cannot produce a receipt for this one.
struct ScrollEvidence {
    let area: AXUIElement
    let frame: CGRect
    let vertical: Bool
    let bar: AXUIElement?
    let value: Double?
    let document: AXUIElement?
    let bounds: CGRect?

    static func find(at hit: AXUIElement, vertical: Bool) -> ScrollEvidence? {
        var node: AXUIElement? = hit
        for _ in 0..<32 {
            guard let e = node else { break }
            let role = AX.string(e, kAXRoleAttribute)
            if role == kAXWindowRole { break }
            if role == kAXScrollAreaRole, let frame = AX.frame(e), !frame.isEmpty {
                let bar = AX.element(e, vertical ? kAXVerticalScrollBarAttribute : kAXHorizontalScrollBarAttribute)
                let items = AX.attr(e, kAXContentsAttribute) as? [AXUIElement]
                let doc = items?.count == 1 ? items?.first : nil
                return ScrollEvidence(area: e, frame: frame, vertical: vertical, bar: bar,
                                      value: position(bar), document: doc, bounds: doc.flatMap(AX.frame))
            }
            node = AX.element(e, kAXParentAttribute)
        }
        return nil
    }

    private static func position(_ bar: AXUIElement?) -> Double? {
        guard let bar, let v = (AX.attr(bar, kAXValueAttribute) as? NSNumber)?.doubleValue,
              (0...1).contains(v) else { return nil }
        return v
    }

    /// A rounded AX value may never reach 1.0. Only tolerate sub-point gaps when
    /// we know the document travel in screen points, not a fixed percentage.
    static func atLimit(_ value: Double, delta: Double, travel: CGFloat?) -> Bool {
        let remaining = delta < 0 ? 1 - value : value
        if remaining == 0 { return true }
        guard let travel, travel.isFinite, travel > 0 else { return false }
        return remaining * travel < 0.5
    }

    func atLimit(_ delta: Double) -> Bool {
        guard let value else { return false }
        let travel = bounds.map { vertical ? $0.height - frame.height : $0.width - frame.width }
        return Self.atLimit(value, delta: delta, travel: travel)
    }

    func receipt(_ delta: Double) -> [String: Any]? {
        guard AX.frame(area) == frame else { return nil }
        var result: [String: Any] = ["viewport": frame.jsonArray, "axis": vertical ? "y" : "x"]
        var moved = false
        if let value, let bar {
            guard let after = Self.position(bar), (after - value) * delta < 0 else { return nil }
            result["before"] = value
            result["after"] = after
            moved = true
        }
        if let doc = document, let old = bounds {
            guard let new = AX.frame(doc), old.size == new.size else { return nil }
            let shift = vertical ? new.minY - old.minY : new.minX - old.minX
            if abs(shift) >= 0.5 {
                guard shift * delta > 0 else { return nil }
                result["content_delta"] = shift
                moved = true
            }
        }
        return moved ? result : nil
    }
}
