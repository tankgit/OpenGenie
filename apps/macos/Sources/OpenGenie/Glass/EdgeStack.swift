import AppKit

/// Where the tabs of one screen edge go (CG, top-down). Tucked cards are layered like files in a folder: each one
/// peeks out `step` below the one behind it, the newest is in front and shows whole. Every tab has a band — the part
/// of it you can see — and hovering a band pops that card out, level with it (docs/02 §7.3).
struct StackLayout {
    static let tabH: CGFloat = 64
    static let step: CGFloat = 22
    static let width: CGFloat = 12      // a tab at rest
    static let outWidth: CGFloat = 17   // the tab of a card that is out right now
    static let gap: CGFloat = 8         // between the stack and a card that popped out of it

    var edgeX: CGFloat                  // the display's physical edge
    var toRight: Bool
    var vis: CGRect                     // the display's visible frame
    var anchorTop: CGFloat              // where the stack wants to start (the first card's height)
    var count: Int

    var step: CGFloat {
        guard count > 1 else { return Self.step }
        return max(8, min(Self.step, (vis.height - 16 - Self.tabH) / CGFloat(count - 1)))
    }
    var height: CGFloat { Self.tabH + CGFloat(max(0, count - 1)) * step }
    var top: CGFloat { max(vis.minY + 8, min(anchorTop, vis.maxY - 8 - height)) }

    func tab(_ i: Int, out: Bool) -> CGRect {
        let w = out ? Self.outWidth : Self.width
        return CGRect(x: toRight ? edgeX - w : edgeX, y: top + CGFloat(i) * step, width: w, height: Self.tabH)
    }

    /// The visible part of tab `i`: `step` high for the ones behind, the whole tab for the front one.
    func band(_ i: Int) -> CGRect {
        let y = top + CGFloat(i) * step
        return CGRect(x: toRight ? edgeX - Self.outWidth - 6 : edgeX, y: y, width: Self.outWidth + 6,
                      height: i == count - 1 ? Self.tabH : step)
    }

    /// The strip that counts as "on the stack".
    var hit: CGRect {
        CGRect(x: toRight ? edgeX - Self.outWidth - 6 : edgeX, y: top - 4, width: Self.outWidth + 6, height: height + 8)
    }

    func slot(at p: CGPoint) -> Int? {
        guard count > 0, hit.contains(p) else { return nil }
        return min(max(Int(floor((p.y - top) / step)), 0), count - 1)
    }

    /// Top-left (window, CG) for a card of window `size` (feather `f` included) popping out of slot `i`: right beside
    /// the stack, centred on its band. The caller keeps it on screen.
    func cardOrigin(_ i: Int, size: CGSize, feather f: CGFloat) -> CGPoint {
        let b = band(i)
        let x = toRight ? edgeX - Self.outWidth - Self.gap - size.width + f : edgeX + Self.outWidth + Self.gap - f
        return CGPoint(x: x, y: b.midY - size.height / 2)
    }
}

/// The tucked cards of one display edge: one click-through window along the edge drawing their tabs.
final class EdgeStack {
    let key: String
    let screenFrame: CGRect   // CG
    let vis: CGRect           // CG
    let toRight: Bool
    let anchorTop: CGFloat
    private(set) var ids: [String] = []
    private(set) var out: Set<String> = []
    /// Where each card belongs in the stack: its old place for a card coming back after a restart, else the end.
    private var ranks: [String: Double] = [:]
    /// The card whose band the pointer is on, and since when (a short dwell before it pops, so a quick sweep is smooth).
    var hoverId: String?
    var hoverSince: CFTimeInterval = 0
    private let panel: StackPanel
    private var views: [String: TabSliver] = [:]
    private static let strip: CGFloat = StackLayout.outWidth + 8

    init(key: String, screenFrame: CGRect, vis: CGRect, toRight: Bool, anchorTop: CGFloat) {
        self.key = key
        self.screenFrame = screenFrame
        self.vis = vis
        self.toRight = toRight
        self.anchorTop = anchorTop
        panel = StackPanel()
        let edgeX = toRight ? screenFrame.maxX : screenFrame.minX
        let f = CGRect(x: toRight ? edgeX - Self.strip : edgeX, y: vis.minY, width: Self.strip, height: vis.height)
        panel.setFrame(Geo.toAppKit(f), display: false)
        panel.orderFrontRegardless()
    }

    var layout: StackLayout {
        StackLayout(edgeX: toRight ? screenFrame.maxX : screenFrame.minX, toRight: toRight, vis: vis, anchorTop: anchorTop, count: ids.count)
    }
    var isEmpty: Bool { ids.isEmpty }
    func contains(_ id: String) -> Bool { ids.contains(id) }

    func id(at p: CGPoint) -> String? { layout.slot(at: p).map { ids[$0] } }
    func band(of id: String) -> CGRect? { ids.firstIndex(of: id).map { layout.band($0) } }
    func cardOrigin(of id: String, size: CGSize) -> CGPoint? {
        ids.firstIndex(of: id).map { layout.cardOrigin($0, size: size, feather: Cards.feather) }
    }

    /// A card joins the stack — in front, or at `rank` (its old place, after a restart). No-op when it is already in it.
    func add(_ id: String, color: NSColor, rank: Double? = nil) {
        guard !ids.contains(id) else { return }
        let k = rank ?? (Double(ranks.count) + 1e6)
        ranks[id] = k
        let at = ids.firstIndex { (ranks[$0] ?? 0) > k } ?? ids.count
        ids.insert(id, at: at)
        let v = TabSliver(toRight: toRight)
        v.accent = color
        views[id] = v
        // it slips in from the edge
        var r = local(layout.tab(at, out: false))
        r.origin.x += toRight ? r.width : -r.width
        v.frame = r
        v.alphaValue = 0
        panel.contentView?.addSubview(v)
        relayout(animated: true)
    }

    func remove(_ id: String) {
        guard let i = ids.firstIndex(of: id) else { return }
        ids.remove(at: i)
        ranks.removeValue(forKey: id)
        out.remove(id)
        if hoverId == id { hoverId = nil }
        if let v = views.removeValue(forKey: id) {
            var r = v.frame
            r.origin.x += toRight ? r.width : -r.width
            NSAnimationContext.runAnimationGroup({ ctx in
                ctx.duration = 0.18
                v.animator().frame = r
                v.animator().alphaValue = 0
            }) { v.removeFromSuperview() }
        }
        relayout(animated: true)
    }

    func setOut(_ id: String, _ on: Bool) {
        guard ids.contains(id), out.contains(id) != on else { return }
        if on { out.insert(id) } else { out.remove(id) }
        relayout(animated: true)
    }

    func setColor(_ id: String, _ c: NSColor) { views[id]?.accent = c }

    func close() {
        panel.orderOut(nil)
    }

    /// CG rect → the panel's (flipped) content coordinates.
    private func local(_ r: CGRect) -> NSRect {
        let origin = CGPoint(x: toRight ? screenFrame.maxX - Self.strip : screenFrame.minX, y: vis.minY)
        return NSRect(x: r.minX - origin.x, y: r.minY - origin.y, width: r.width, height: r.height)
    }

    private func relayout(animated: Bool) {
        let l = layout
        for (i, id) in ids.enumerated() {
            guard let v = views[id] else { continue }
            v.layer?.zPosition = CGFloat(i)   // back → front by place, whatever order they arrived in
            v.depth = ids.count - 1 - i
            v.active = out.contains(id)
            v.front = i == ids.count - 1
            let r = local(l.tab(i, out: out.contains(id)))
            if animated {
                NSAnimationContext.runAnimationGroup { ctx in
                    ctx.duration = 0.22
                    ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.16, 1, 0.3, 1)
                    ctx.allowsImplicitAnimation = true
                    v.animator().frame = r
                    v.animator().alphaValue = 1
                }
            } else {
                v.frame = r
                v.alphaValue = 1
            }
        }
        panel.orderFrontRegardless()
    }

    /// The stack for an offscreen render (SelfTest): the same views, laid out in a plain view.
    static func preview(size: CGSize, colors: [NSColor], out: Int?) -> NSView {
        let root = FlippedView(frame: NSRect(origin: .zero, size: size))
        root.wantsLayer = true
        root.layer?.backgroundColor = NSColor(calibratedRed: 0.16, green: 0.17, blue: 0.21, alpha: 1).cgColor
        let l = StackLayout(edgeX: size.width, toRight: true, vis: CGRect(origin: .zero, size: size), anchorTop: 40, count: colors.count)
        for (i, c) in colors.enumerated() {
            let v = TabSliver(toRight: true)
            v.accent = c
            v.depth = colors.count - 1 - i
            v.front = i == colors.count - 1
            v.active = i == out
            v.frame = l.tab(i, out: i == out)
            root.addSubview(v)
        }
        return root
    }
}

private final class FlippedView: NSView {
    override var isFlipped: Bool { true }
}

/// The click-through window along an edge that holds a stack's tabs.
private final class StackPanel: NSPanel {
    init() {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 24, height: 200),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        ignoresMouseEvents = true          // hover is watched globally; clicks pass through
        level = NSWindow.Level(rawValue: NSWindow.Level.popUpMenu.rawValue - 1)
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        let v = FlippedView(frame: NSRect(x: 0, y: 0, width: 24, height: 200))
        v.wantsLayer = true
        v.autoresizingMask = [.width, .height]
        contentView = v
    }
}

/// One tucked card's tab: a dark sliver flush with the display edge, rounded on the inside, the card's colour as a lit
/// line along its inner edge and three pixel grips near its top (the part that shows when it sits behind others).
/// The card that is out has a wider, brighter tab.
final class TabSliver: NSView {
    let toRight: Bool
    var accent = NSColor(calibratedRed: 0.49, green: 0.55, blue: 1.0, alpha: 1) { didSet { needsDisplay = true } }
    var active = false { didSet { if active != oldValue { needsDisplay = true } } }
    var depth = 0 { didSet { if depth != oldValue { needsDisplay = true } } }
    var front = true { didSet { if front != oldValue { needsDisplay = true } } }

    init(toRight: Bool) {
        self.toRight = toRight
        super.init(frame: .zero)
        wantsLayer = true
        layerContentsRedrawPolicy = .onSetNeedsDisplay
        layer?.shadowColor = NSColor.black.cgColor
        layer?.shadowOpacity = 0.55
        layer?.shadowRadius = 3.5
        layer?.shadowOffset = .zero
    }
    required init?(coder: NSCoder) { fatalError() }

    override var isFlipped: Bool { true }
    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        guard let g = NSGraphicsContext.current?.cgContext else { return }
        g.saveGState()
        if !toRight {   // drawn for the right edge; mirrored for the left one
            g.translateBy(x: bounds.width, y: 0)
            g.scaleBy(x: -1, y: 1)
        }
        let dark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        let r = bounds.insetBy(dx: 0, dy: 1)
        let cr: CGFloat = 6
        let path = NSBezierPath()
        path.move(to: CGPoint(x: r.maxX, y: r.minY))
        path.line(to: CGPoint(x: r.minX + cr, y: r.minY))
        path.curve(to: CGPoint(x: r.minX, y: r.minY + cr), controlPoint1: CGPoint(x: r.minX + cr * 0.45, y: r.minY),
                   controlPoint2: CGPoint(x: r.minX, y: r.minY + cr * 0.45))
        path.line(to: CGPoint(x: r.minX, y: r.maxY - cr))
        path.curve(to: CGPoint(x: r.minX + cr, y: r.maxY), controlPoint1: CGPoint(x: r.minX, y: r.maxY - cr * 0.45),
                   controlPoint2: CGPoint(x: r.minX + cr * 0.45, y: r.maxY))
        path.line(to: CGPoint(x: r.maxX, y: r.maxY))
        path.close()
        // deeper in the stack = a touch darker, like the files further back in a folder
        let shade = CGFloat(min(depth, 4)) * 0.025
        (dark ? NSColor(calibratedWhite: 0.10 - shade, alpha: active ? 0.9 : 0.8)
              : NSColor(calibratedWhite: 0.97 - shade * 2, alpha: active ? 0.94 : 0.86)).setFill()
        path.fill()
        // the top edge of each "file" catches a little light, so the layers read apart
        NSColor(calibratedWhite: 1, alpha: dark ? (active ? 0.22 : 0.12) : 0.5).setFill()
        NSBezierPath(rect: NSRect(x: r.minX + cr, y: r.minY, width: r.width - cr, height: 1)).fill()
        // the card's colour along the inner edge
        let a = active ? 1.0 : max(0.5, 0.85 - CGFloat(depth) * 0.08)
        let line = NSBezierPath(roundedRect: NSRect(x: 1, y: r.minY + 4, width: active ? 2.2 : 1.6, height: r.height - 8),
                                xRadius: 1, yRadius: 1)
        NSGraphicsContext.saveGraphicsState()
        let glow = NSShadow()
        glow.shadowColor = accent.withAlphaComponent(active ? 0.95 : 0.6)
        glow.shadowBlurRadius = active ? 9 : 6
        glow.shadowOffset = .zero
        glow.set()
        accent.withAlphaComponent(a).setFill()
        line.fill()
        NSGraphicsContext.restoreGraphicsState()
        // three pixel grips near the top: visible even when only the band of this tab shows
        accent.withAlphaComponent(active ? 0.95 : 0.55).setFill()
        let gx = active ? 7.5 : 5.2
        for i in 0..<3 {
            let cy = r.minY + 6.5 + CGFloat(i) * 4.2
            NSBezierPath(rect: NSRect(x: gx, y: cy, width: 2, height: 2)).fill()
        }
        g.restoreGState()
    }
}
