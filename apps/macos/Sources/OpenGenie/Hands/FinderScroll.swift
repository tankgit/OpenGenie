import AppKit
import ApplicationServices

/// One vertical page in the current Finder directory. Never send a wheel event to the pointer.
struct FinderScroll {
    enum Failure: Error {
        case unavailable, changed, top, bottom, fits, unverified
    }

    let area: AXUIElement
    let content: AXUIElement
    let view: String

    // The sidebar is also an AXOutline with its own vertical scrollbar. Identify the file view
    // by its Finder identifier and AXContents, never by the label, focus, size or screen X.
    static func locate(in window: AXUIElement) throws -> FinderScroll {
        var candidates = [FinderScroll]()
        func inspect(_ node: AXUIElement, depth: Int) {
            guard depth < 9 else { return }
            let role = AX.string(node, kAXRoleAttribute)
            switch role {
            case kAXWindowRole, kAXSplitGroupRole, kAXGroupRole:
                for child in AX.children(node).prefix(32) { inspect(child, depth: depth + 1) }
            case kAXScrollAreaRole:
                guard let objects = AX.attr(node, kAXContentsAttribute) as? [AXUIElement], objects.count == 1,
                      let fileView = objects.first, let id = AX.string(fileView, kAXIdentifierAttribute),
                      (id == "ListView" && AX.string(fileView, kAXRoleAttribute) == kAXOutlineRole) ||
                      (id == "IconView" && AX.string(fileView, kAXRoleAttribute) == kAXListRole) else { return }
                candidates.append(FinderScroll(area: node, content: fileView, view: id))
            case kAXBrowserRole:
                // Earlier columns are ancestors of the current folder, even if they are scrollable.
                guard AX.string(node, kAXIdentifierAttribute) == "ColumnView",
                      let columns = AX.attr(node, kAXColumnsAttribute) as? [AXUIElement], let last = columns.last,
                      let objects = AX.attr(last, kAXContentsAttribute) as? [AXUIElement], objects.count == 1,
                      let list = objects.first, AX.string(list, kAXRoleAttribute) == kAXListRole,
                      let browser = AX.frame(node), let column = AX.frame(last), browser.contains(column.center) else { return }
                candidates.append(FinderScroll(area: last, content: list, view: "ColumnView"))
            default: break
            }
        }
        inspect(window, depth: 0)
        guard candidates.count == 1, let result = candidates.first,
              let owner = AX.window(of: result.content), CFEqual(owner, window),
              let frame = AX.frame(window), let viewport = AX.frame(result.area),
              viewport.height > 2, viewport.width > 2, frame.contains(viewport.center) else { throw Failure.unavailable }
        return result
    }

    struct Movement {
        let before: Double, after: Double, contentDY: CGFloat, viewport: CGRect
        let travel: CGFloat
        var top: Bool { ScrollEvidence.atLimit(after, delta: 1, travel: travel) }
        var bottom: Bool { ScrollEvidence.atLimit(after, delta: -1, travel: travel) }
    }

    /// Read the current page even when there is no scroll bar. The caller pins the
    /// focused window, content, geometry and previous position across a scan.
    func snapshot() throws -> Movement {
        guard let viewport = AX.frame(area), let rect = AX.frame(content), rect.intersects(viewport)
        else { throw Failure.unavailable }
        let travel = max(0, rect.height - viewport.height)
        var position = 0.0
        if travel > 2 {
            guard let bar = AX.element(area, kAXVerticalScrollBarAttribute),
                  let value = (AX.attr(bar, kAXValueAttribute) as? NSNumber)?.doubleValue,
                  (0...1).contains(value) else { throw Failure.unavailable }
            position = value
        }
        return Movement(before: position, after: position, contentDY: 0, viewport: viewport, travel: travel)
    }

    /// Verify both the normalized scrollbar and the document origin in the same viewport.
    func scroll(dy: Double, validate: () throws -> Void) throws -> Movement {
        guard dy.isFinite, abs(dy) >= 1, let viewport = AX.frame(area), let initial = AX.frame(content),
              initial.intersects(viewport) else { throw Failure.unavailable }
        let range = initial.height - viewport.height
        guard range > 2 else { throw Failure.fits }
        guard let bar = AX.element(area, kAXVerticalScrollBarAttribute),
              let before = (AX.attr(bar, kAXValueAttribute) as? NSNumber)?.doubleValue,
              (0...1).contains(before) else { throw Failure.unavailable }
        // Keep some of the previous page visible for overlap and deduplication.
        let delta = min(max(dy, -0.8 * viewport.height), 0.8 * viewport.height)
        let target = min(1, max(0, before - delta / range))
        guard !ScrollEvidence.atLimit(before, delta: dy, travel: range) else { throw dy < 0 ? Failure.bottom : Failure.top }
        try validate()
        guard AX.frame(area) == viewport, AX.frame(content) == initial,
              (AX.attr(bar, kAXValueAttribute) as? NSNumber)?.doubleValue == before else { throw Failure.changed }
        guard AX.set(bar, kAXValueAttribute, NSNumber(value: target)) else { throw Failure.unverified }
        for _ in 0..<6 {
            Thread.sleep(forTimeInterval: 0.04)
            do { try validate() } catch Failure.changed { throw Failure.unverified }
            guard AX.frame(area) == viewport, let rect = AX.frame(content), rect.size == initial.size,
                  let after = (AX.attr(bar, kAXValueAttribute) as? NSNumber)?.doubleValue,
                  (0...1).contains(after) else { throw Failure.unverified }
            let movement = rect.minY - initial.minY
            if (after - before) * dy < 0, movement * dy > 0, abs(movement) >= 0.5 {
                return Movement(before: before, after: after, contentDY: movement, viewport: viewport, travel: range)
            }
        }
        throw Failure.unverified
    }
}
