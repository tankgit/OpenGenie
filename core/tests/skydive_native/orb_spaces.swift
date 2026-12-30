// Compile in place of the App's main.swift. Uses real WindowServer hit tests on each attached
// display, local input events and simulated desktop notifications. No system mouse events or Core.
import AppKit

@main
struct OrbSpaces {
    static func main() {
        NSApplication.shared.setActivationPolicy(.prohibited)
        precondition(Bundle.main.bundleIdentifier == nil && !NSScreen.screens.isEmpty)
        let stage = Stage.shared, handle = OrbHandle.shared
        let saved = Prefs.orbHome
        stage.start()
        let panel = handle.window!, view = panel.contentView!
        let below = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        below.level = .popUpMenu
        below.hidesOnDeactivate = false
        below.animationBehavior = .none
        below.collectionBehavior = Stage.orbBehavior
        below.isOpaque = false
        below.backgroundColor = NSColor.blue.withAlphaComponent(0.04)
        below.hasShadow = false
        defer { stage.setMode(.off); below.orderOut(nil); Prefs.orbHome = saved }
        func wait(_ seconds: Double = 0.05) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }
        func change(_ name: Notification.Name = NSWorkspace.activeSpaceDidChangeNotification) {
            NSWorkspace.shared.notificationCenter.post(name: name, object: NSWorkspace.shared)
        }
        func hit(_ p: NSPoint) -> Int { NSWindow.windowNumber(at: p, belowWindowWithWindowNumber: 0) }
        func check(_ point: CGPoint) {
            wait()
            precondition(stage.ember.presentationCenter == point && stage.presentationEmberCenter == point)
            precondition(panel.isVisible && panel.isOnActiveSpace && !panel.ignoresMouseEvents)
            precondition(Geo.toCG(panel.frame).center.distance(to: point) < 1.5)
            precondition(hit(panel.frame.center) == panel.windowNumber)
        }
        func event(_ type: NSEvent.EventType, at point: CGPoint, flags: NSEvent.ModifierFlags = []) -> NSEvent {
            let p = NSPoint(x: point.x, y: Geo.primaryHeight - point.y)
            return NSEvent.mouseEvent(with: type, location: panel.convertPoint(fromScreen: p), modifierFlags: flags,
                                     timestamp: CACurrentMediaTime(), windowNumber: panel.windowNumber,
                                     context: nil, eventNumber: 0, clickCount: 1, pressure: 0.5)!
        }
        var clicks = 0, menus = 0, samples = 0
        handle.onClick = { clicks += 1 }
        handle.onMenu = { _, _ in menus += 1 }
        let screens = NSScreen.screens
        for screen in screens + screens {
            let frame = Geo.visibleFrame(of: screen)
            let c = frame.center + CGPoint(x: 99, y: 93)
            below.setFrame(Geo.toAppKit(CGRect(x: c.x - 44, y: c.y - 44, width: 88, height: 88)), display: true)
            below.orderFrontRegardless()
            stage.moveEmber(to: c)
            check(c)
            for i in stride(from: -12, through: 12, by: 2) {
                for j in stride(from: -12, through: 12, by: 2) {
                    precondition(hit(panel.frame.center + CGPoint(x: i, y: j)) == panel.windowNumber)
                    samples += 1
                }
            }
            precondition(hit(panel.frame.center + CGPoint(x: 22, y: 0)) == below.windowNumber)
            precondition(view.hitTest(NSPoint(x: 1, y: 1)) == nil)
            precondition(view.hitTest(view.bounds.center) === view)
            panel.orderOut(nil); wait()
            precondition(hit(below.frame.center) == below.windowNumber)
            change(); check(c)
            panel.setFrameOrigin(panel.frame.origin + CGPoint(x: 90, y: 0))
            change(); check(c)
            panel.ignoresMouseEvents = true
            change(NSWorkspace.screensDidWakeNotification); check(c)
            panel.ignoresMouseEvents = true
            handle.checkApproach(c + CGPoint(x: 200, y: 0))
            handle.checkApproach(c); check(c)
        }
        let home = stage.emberCenter
        change()
        stage.makeRoom(for: Geo.visibleFrame(of: screens.last!))
        let parked = stage.ember.presentationCenter
        precondition(parked != home)
        panel.orderOut(nil) // delayed loss during the transition, after the body has moved
        wait(0.45); check(parked)
        NotificationCenter.default.post(name: NSApplication.didChangeScreenParametersNotification, object: NSApp)
        check(parked)
        stage.endOperationSpace(); check(home)
        view.mouseDown(with: event(.leftMouseDown, at: home))
        change()
        let drop = Geo.visibleFrame(of: screens.first!).center
        view.mouseDragged(with: event(.leftMouseDragged, at: drop))
        change()
        precondition(handle.pressed && handle.dragging && handle.window === panel)
        view.mouseUp(with: event(.leftMouseUp, at: drop))
        precondition(!handle.pressed && !handle.dragging && Prefs.orbHome == drop && clicks == 0)
        check(drop)
        view.mouseDown(with: event(.leftMouseDown, at: drop))
        change(); view.mouseUp(with: event(.leftMouseUp, at: drop))
        view.rightMouseDown(with: event(.rightMouseDown, at: drop))
        view.mouseDown(with: event(.leftMouseDown, at: drop, flags: .control))
        view.mouseUp(with: event(.leftMouseUp, at: drop, flags: .control))
        precondition(clicks == 1 && menus == 2)
        view.mouseDown(with: event(.leftMouseDown, at: drop))
        change()
        // A real press in another app may postpone the check until the mouse is released.
        for _ in 0..<10 where handle.pressed { wait(0.4) }
        precondition(!handle.pressed)
        view.mouseUp(with: event(.leftMouseUp, at: drop)) // late mouse-up must not fire a click
        precondition(clicks == 1)
        handle.onHover = { if $0 { SenseFan.shared.show() } else { SenseFan.shared.hoverEnded() } }
        view.mouseEntered(with: event(.mouseMoved, at: drop))
        let fan = NSApp.windows.filter { $0.isVisible && $0.frame.width == 26 && $0.frame.height == 26 }
        precondition(fan.count == 4 && stage.ember.hovered)
        fan.forEach { $0.orderOut(nil) }
        change()
        precondition(fan.allSatisfy { $0.isVisible && $0.collectionBehavior == panel.collectionBehavior })
        view.mouseExited(with: event(.mouseMoved, at: drop))
        stage.setMode(.off)
        change()
        NotificationCenter.default.post(name: NSApplication.didChangeScreenParametersNotification, object: NSApp)
        wait(0.45)
        precondition(!stage.ember.shown && !panel.isVisible && !SenseFan.shared.visible)
        precondition(fan.allSatisfy { !$0.isVisible } && hit(panel.frame.center) != panel.windowNumber)
        print("Orb hit tests passed on \(screens.count) displays, \(samples) samples, recovery, hover, drag, menus and off mode")
    }
}
