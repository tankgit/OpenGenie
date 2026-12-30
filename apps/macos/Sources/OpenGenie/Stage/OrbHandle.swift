import AppKit

/// The orb's one hand-hold. The stage overlays stay fully click-through; this small round, non-activating panel sits
/// exactly over the orb so it can be touched: left-click opens the mist input (click again to close it), right-click
/// or ⌃-click opens the Genie menu, and hovering makes the orb perk up.
final class OrbHandle {
    static let shared = OrbHandle()
    /// Orb body is ~27 pt across; a little slack covers its breathing, hops and the listening ring.
    static let size: CGFloat = 36

    var onClick: (() -> Void)?
    var onMenu: ((NSEvent, NSView) -> Void)?
    /// The pointer entered (true) or left (false) the orb.
    var onHover: ((Bool) -> Void)?
    private var panel: NSPanel?
    private var transitionCheck: DispatchWorkItem?
    private var refreshOnRelease = false
    private var pointerNear = false
    /// The hand-hold's window (clicks on it belong to the orb, not to whatever else is listening).
    var window: NSWindow? { panel }
    var dragging: Bool { (panel?.contentView as? OrbHitView)?.dragging == true }
    var pressed: Bool { (panel?.contentView as? OrbHitView)?.pressed == true }

    /// `c` is the orb centre in global CG coordinates (top-left origin).
    func show(at c: CGPoint, reorder: Bool = false) {
        let p = panel ?? make()
        panel = p
        let r = CGRect(x: c.x - Self.size / 2, y: c.y - Self.size / 2, width: Self.size, height: Self.size)
        p.setFrame(Geo.toAppKit(r), display: true)
        if reorder || !p.isVisible { p.orderFrontRegardless() }
    }

    /// Spaces can finish rearranging windows after the notification. Check once more after the
    /// transition, always against the live body (it may have moved to make room for an action).
    func refreshAfterTransition() {
        transitionCheck?.cancel()
        refreshOnRelease = pressed
        if !pressed { refreshHitPanel(force: true) }
        scheduleCheck()
    }

    private func scheduleCheck() {
        let check = DispatchWorkItem { [weak self] in
            guard let self else { return }
            if self.refreshOnRelease {
                // Spaces can interrupt mouse capture. Wait out a real drag, but clear a lost
                // release without committing the drag or turning a late mouse-up into a click.
                guard NSEvent.pressedMouseButtons & 1 == 0 else { self.scheduleCheck(); return }
                (self.panel?.contentView as? OrbHitView)?.cancelPress()
                self.refreshOnRelease = false
            }
            self.refreshHitPanel(force: false)
        }
        transitionCheck = check
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35, execute: check)
    }

    /// Catch missed Space notifications without polling WindowServer on every frame.
    func checkApproach(_ mouse: CGPoint) {
        let near = mouse.distance(to: Stage.shared.ember.presentationCenter) < Self.size * 2
        defer { pointerNear = near }
        if near && !pointerNear { refreshHitPanel(force: false) }
    }

    private func refreshHitPanel(force: Bool) {
        let ember = Stage.shared.ember
        guard ember.shown, !NSApp.isHidden, !pressed, let p = panel else { return }
        let c = ember.presentationCenter
        let point = NSPoint(x: c.x, y: Geo.primaryHeight - c.y)
        // isVisible means ordered, not necessarily reachable on this desktop. If the settled
        // hit test still misses, detach and rejoin without changing the window or its level.
        if !force, p.isVisible, p.isOnActiveSpace, !p.ignoresMouseEvents,
           p.frame.center.distance(to: point) < 1.5,
           NSWindow.windowNumber(at: point, belowWindowWithWindowNumber: 0) == p.windowNumber { return }
        if p.isVisible && (!force || !p.isOnActiveSpace) { p.orderOut(nil) }
        p.ignoresMouseEvents = false
        p.contentView?.needsDisplay = true
        show(at: c, reorder: true)
        if SenseFan.shared.visible { SenseFan.shared.show() }
    }

    func hide() {
        transitionCheck?.cancel()
        refreshOnRelease = false
        pointerNear = false
        (panel?.contentView as? OrbHitView)?.cancelPress()
        panel?.orderOut(nil)
        Stage.shared.ember.hovered = false
    }

    private func make() -> NSPanel {
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: Self.size, height: Self.size),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.animationBehavior = .none // An invisible hit target must never fade in or out.
        // Above the mist (popUpMenu), whose transparent margin reaches up to the orb; below the stage overlays,
        // which draw the orb itself on top of this panel.
        p.level = NSWindow.Level(rawValue: NSWindow.Level.popUpMenu.rawValue + 1)
        p.collectionBehavior = Stage.orbBehavior
        p.hidesOnDeactivate = false
        p.isReleasedWhenClosed = false
        p.becomesKeyOnlyIfNeeded = true
        p.isMovable = false   // OrbHitView owns dragging, not the panel's native window drag
        // Explicitly take mouse events even though the panel is (almost) fully transparent.
        p.ignoresMouseEvents = false
        let v = OrbHitView(frame: NSRect(x: 0, y: 0, width: Self.size, height: Self.size))
        v.handle = self
        p.contentView = v
        return p
    }

    fileprivate func click() { onClick?() }
    fileprivate func menu(_ e: NSEvent, _ v: NSView) { onMenu?(e, v) }
    fileprivate func hover(_ on: Bool) { onHover?(on) }
    fileprivate func beganDrag() { SenseFan.shared.hideNow(); Stage.shared.ember.hovered = true }
    fileprivate func dragged(to c: CGPoint) { Stage.shared.moveEmber(to: c) }
    fileprivate func released(dragged: Bool) {
        if dragged { Stage.shared.commitEmberHome() }
        if dragged || refreshOnRelease { refreshAfterTransition() }
    }
}

private final class OrbHitView: NSView {
    weak var handle: OrbHandle?
    private var tracking: NSTrackingArea?

    override var isOpaque: Bool { false }

    override func draw(_ dirtyRect: NSRect) {
        // An all-but-invisible disc: the window server skips fully clear pixels when routing clicks.
        NSColor.black.withAlphaComponent(0.01).setFill()
        NSBezierPath(ovalIn: bounds).fill()
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        let p = convert(point, from: superview)
        return hypot(p.x - bounds.midX, p.y - bounds.midY) <= bounds.width / 2 ? self : nil
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    /// A press that stays put is a click (open the input); one that moves is a drag of the orb itself.
    private var downAt: CGPoint?
    var pressed: Bool { downAt != nil }
    private(set) var dragging = false
    func cancelPress() {
        downAt = nil
        dragging = false
    }

    // Use the position of this event, not the cursor's later location when a
    // busy main thread catches up and processes down, drag and up together.
    private func location(_ e: NSEvent) -> NSPoint {
        e.window?.convertPoint(toScreen: e.locationInWindow) ?? NSEvent.mouseLocation
    }

    override func mouseDown(with e: NSEvent) {
        if e.modifierFlags.contains(.control) { cancelPress(); handle?.menu(e, self); return }
        downAt = location(e)
        dragging = false
    }
    override func mouseDragged(with e: NSEvent) {
        guard let d = downAt else { return }
        let p = location(e)
        if !dragging, hypot(p.x - d.x, p.y - d.y) > 4 {
            dragging = true
            handle?.beganDrag()
        }
        if dragging { handle?.dragged(to: Geo.toCG(point: p)) }
    }
    override func mouseUp(with e: NSEvent) {
        guard pressed else { return }
        let moved = dragging
        cancelPress()
        handle?.released(dragged: moved)
        if !moved { handle?.click() }
    }
    override func rightMouseDown(with e: NSEvent) { handle?.menu(e, self) }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = tracking { removeTrackingArea(t) }
        let t = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self)
        addTrackingArea(t)
        tracking = t
    }
    override func mouseEntered(with e: NSEvent) {
        guard !dragging else { return }
        Stage.shared.ember.hovered = true
        handle?.hover(true)
    }
    override func mouseExited(with e: NSEvent) {
        Stage.shared.ember.hovered = false
        handle?.hover(false)
    }
}
