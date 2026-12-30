// Compile with the App sources instead of main.swift. No bridge, microphone,
// real input events or saved home preferences are involved.
import AppKit

@main
struct OrbLifecycle {
    static func main() {
        NSApplication.shared.setActivationPolicy(.prohibited)
        let app = AppDelegate(), stage = Stage.shared
        guard let screen = NSScreen.screens.first else { fatalError("No screen") }
        let visible = Geo.visibleFrame(of: screen)
        stage.showEmber()
        let home = stage.emberCenter
        func start(_ id: String) {
            app.updateTaskState(["active": true, "operation": id])
            precondition(stage.aura.mode == .thinking && stage.dust.has("think"))
        }
        func finish(_ id: String, _ outcome: String) {
            app.updateTaskState(["active": false, "operation": id, "outcome": outcome])
        }
        func aligned(_ point: CGPoint) {
            let panel = Geo.toCG(OrbHandle.shared.window!.frame)
            precondition(stage.presentationEmberCenter == point && stage.ember.presentationCenter == point)
            precondition(panel.center.distance(to: point) < 1.5)
        }
        // No operation ID: Classic must not opt into workspace tracking.
        app.updateTaskState(["active": true])
        stage.protect(nil, window: visible)
        aligned(home)
        app.updateTaskState(["active": false])
        start("layout")
        stage.protect(nil, window: visible)
        let corner = stage.presentationEmberCenter
        precondition(corner != home && stage.captionBesideOrb)
        aligned(corner)
        let blocked = CGRect(origin: corner, size: .zero)
        stage.protect(.init(blocked), window: visible)
        let moved = stage.presentationEmberCenter
        precondition(corner.distance(to: moved) > 60)
        aligned(moved)
        stage.recheckOperationSpace()
        aligned(moved)
        stage.finishAction()
        finish("layout", "done")
        aligned(home)
        precondition(!stage.captionBesideOrb)
        for key in ["done", "failed", "cancelled", "needs_confirmation"] {
            start(key)
            stage.makeRoom(for: visible)
            aligned(stage.presentationEmberCenter)
            finish(key, key)
            precondition(stage.aura.mode == .ambient && !stage.dust.has("think"))
            aligned(home)
        }
        start("one"); start("two"); finish("one", "cancelled")
        precondition(stage.dust.has("think"))
        stage.makeRoom(for: visible)
        let drop = CGPoint(x: visible.midX + 70, y: visible.midY)
        let handle = OrbHandle.shared, window = handle.window!, view = window.contentView!
        func mouse(_ type: NSEvent.EventType, _ point: CGPoint) -> NSEvent {
            let global = CGPoint(x: point.x, y: Geo.primaryHeight - point.y)
            return NSEvent.mouseEvent(with: type, location: window.convertPoint(fromScreen: global),
                                      modifierFlags: [], timestamp: CACurrentMediaTime(), windowNumber: window.windowNumber,
                                      context: nil, eventNumber: 0, clickCount: 1, pressure: 0.5)!
        }
        var clicks = 0
        handle.onClick = { clicks += 1 }
        view.mouseDown(with: mouse(.leftMouseDown, stage.presentationEmberCenter))
        let held = stage.presentationEmberCenter
        stage.protect(.init(CGRect(origin: held, size: .zero)), window: visible)
        aligned(held)
        view.mouseDragged(with: mouse(.leftMouseDragged, drop))
        precondition(handle.dragging)
        stage.makeRoom(for: visible)
        aligned(drop)
        // The test binary has its own UserDefaults domain, not the App's.
        precondition(Bundle.main.bundleIdentifier == nil)
        let saved = Prefs.orbHome
        view.mouseUp(with: mouse(.leftMouseUp, drop))
        precondition(!handle.dragging && clicks == 0 && Prefs.orbHome == drop)
        Prefs.orbHome = saved
        view.mouseDown(with: mouse(.leftMouseDown, drop))
        view.mouseUp(with: mouse(.leftMouseUp, drop))
        precondition(clicks == 1)
        stage.recheckOperationSpace()
        aligned(drop)
        stage.protect(nil, window: visible)
        aligned(drop)
        stage.dust.step(dt: 0.016, now: CACurrentMediaTime())
        let ring = stage.dust.formations["think"]!.points
        precondition(ring.count == 12 && ring.allSatisfy { abs($0.distance(to: drop) - 23) < 0.1 })
        stage.setMode(.working)
        finish("two", "done")
        aligned(drop)
        precondition(stage.aura.mode == .ambient && !stage.dust.has("think"))
        start("three"); stage.setMode(.engaged); finish("three", "done")
        precondition(stage.aura.mode == .engaged)
        start("disconnect"); app.updateTaskState(["active": false])
        precondition(stage.aura.mode == .ambient && !stage.dust.has("think"))
        // Drain the real off-main window reads. A finished operation must not
        // reclaim the panel even when an old observation arrives late.
        RunLoop.main.run(until: Date().addingTimeInterval(0.2))
        aligned(drop)
        OrbHandle.shared.hide()
        print("Orb task cleanup, stale finish, manual position, ring and hit panel passed")
        if CommandLine.arguments.contains("--mist") { checkMist(app, stage, visible) }
    }

    // Opt in: mounts the real nonactivating subtitle panel without launching the
    // bridge. Use OPENGENIE_WEB_DIR pointing to apps/macos/web if built outside the repo.
    static func checkMist(_ app: AppDelegate, _ stage: Stage, _ visible: CGRect) {
        let mist = Mist.shared
        func wait(_ seconds: Double) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }
        func check(avoiding window: CGRect? = nil) {
            wait(0.45) // sample after the old 220ms frame animation would have finished
            let panel = NSApp.windows.compactMap { $0 as? GlassPanel }.first { $0.isVisible }!
            let actual = panel.cgFrame.insetBy(dx: panel.feather, dy: panel.feather)
            let handle = Geo.toCG(OrbHandle.shared.window!.frame)
            let expected = OperationLayout.caption(orb: stage.presentationEmberCenter, size: mist.workspaceSize,
                                                   visible: visible, beside: stage.captionBesideOrb)
            let error = expected.center.distance(to: actual.center)
            precondition(actual.width > 30 && actual.height > 12 && visible.contains(actual))
            precondition(!actual.intersects(handle) && error < 1.5 && actual.size == expected.size)
            if let window { precondition(!window.intersects(actual) && !window.intersects(handle)) }
            print("Mist width=\(actual.width) beside=\(stage.captionBesideOrb) position error=\(error)pt")
        }
        let saved = Prefs.orbHome
        stage.resetEmberHome()
        Prefs.orbHome = saved
        let home = stage.emberCenter
        app.updateTaskState(["active": true, "operation": "fixture"])
        let left = Hands.layoutRect("left", in: visible)!, right = Hands.layoutRect("right", in: visible)!
        stage.protect(nil, window: left)
        mist.status("正在检查字幕的位置")
        wait(0.65)
        check(avoiding: left)
        mist.status("正在检查更长的操作字幕，窗口贴右边时也应该让开")
        stage.protect(nil, window: right)
        check(avoiding: right)
        stage.protect(nil, window: visible)
        check()
        let corner = stage.presentationEmberCenter
        stage.protect(.init(CGRect(origin: corner, size: .zero)), window: visible)
        precondition(corner.distance(to: stage.presentationEmberCenter) > 60)
        check()
        app.updateTaskState(["active": false, "operation": "fixture", "outcome": "done"])
        wait(0.45)
        precondition(stage.presentationEmberCenter == home)
        OrbHandle.shared.hide()
    }
}
