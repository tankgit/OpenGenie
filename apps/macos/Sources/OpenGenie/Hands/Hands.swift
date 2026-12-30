import AppKit
import ApplicationServices

struct HandsError: Error {
    let code: String
    let message: String
    static func stale(_ what: String = "target") -> HandsError { HandsError(code: "stale", message: "\(what) not found or no longer on screen") }
    static let interrupted = HandsError(code: "interrupted", message: "user took over the mouse/keyboard; task paused")
    static let cancelled = HandsError(code: "cancelled", message: "cancelled by the user (Esc)")
    static let halted = HandsError(code: "halted", message: "hands are paused; call hands.resume after the user agrees")
    static func bad(_ m: String) -> HandsError { HandsError(code: "bad_request", message: m) }
}

/// The five-stage action pipeline (06 §3): resolve → preview → execute → verify → journal.
final class Hands {
    static let shared = Hands()
    let queue = DispatchQueue(label: "genie.hands", qos: .userInitiated)

    enum Interrupt { case user, cancel }
    private let lock = NSLock()
    private var background = false
    private var interruptFlag: Interrupt?
    private var haltReason: Interrupt?
    private(set) var busy = false
    var enabled = true
    var onInterrupted: ((Interrupt) -> Void)?

    private var lastActionPoint: CGPoint?
    private var lastActionTime: CFTimeInterval = 0
    private var cursorOrigin: CGPoint?
    private var movedCursor = false
    private var userTouchedCursor = false
    // Only a matching, single-use aim can dispatch an event after the core rechecks the DOM.
    private struct WebAim {
        let id: String, pid: pid_t, window: CGWindowID, viewport: CGRect, point: CGPoint, time: CFTimeInterval, input: UInt64
    }
    private var webAim: WebAim?
    private var safariPage: SafariPage?
    private var inputSequence: UInt64 = 0
    func notePhysicalInput() { lock.lock(); inputSequence &+= 1; lock.unlock() }
    var physicalInput: UInt64 { lock.lock(); defer { lock.unlock() }; return inputSequence }

    private struct JournalEntry { let desc: String; let undo: () throws -> Void }
    private var journal: [JournalEntry] = []

    // MARK: Control (called from main thread)

    /// Physical user input or Esc while acting.
    func interrupt(_ i: Interrupt) {
        lock.lock()
        if background && i == .user { lock.unlock(); return }
        let wasBusy = busy
        if wasBusy || i == .cancel { interruptFlag = i; haltReason = i }
        if i == .user { userTouchedCursor = true }
        lock.unlock()
        if wasBusy {
            onMain {
                Stage.shared.hideHand()
                Stage.shared.clear("act")
                Stage.shared.clearGhostFrames()
                if i == .user { Stage.shared.pausedGlyph(near: Geo.mouse()) }
            }
            onInterrupted?(i)
        }
    }
    func noteUserMouse() { lock.lock(); userTouchedCursor = true; lock.unlock() }
    func resume() { lock.lock(); haltReason = nil; interruptFlag = nil; lock.unlock() }

    func beginTask() {
        lock.lock(); haltReason = nil; interruptFlag = nil; lock.unlock()
        onMain { Stage.shared.beginOperationSpace() }
        queue.async { self.webAim = nil; self.cursorOrigin = Synth.cursor; self.movedCursor = false; self.userTouchedCursor = false }
    }

    /// "借用光标，归还光标" (06 §3.2).
    func endTask() {
        queue.async {
            defer { self.webAim = nil; self.cursorOrigin = nil; self.movedCursor = false }
            guard let o = self.cursorOrigin, self.movedCursor, !self.userTouchedCursor, self.haltReason == nil else { return }
            self.lock.lock(); self.busy = true; self.interruptFlag = nil; self.lock.unlock()
            try? self.glide(to: o, show: false)
            self.lock.lock(); self.busy = false; self.lock.unlock()
        }
    }

    private func checkInterrupt() throws {
        lock.lock(); let f = interruptFlag; lock.unlock()
        if let f { throw f == .user ? HandsError.interrupted : HandsError.cancelled }
    }
    private func wait(_ s: Double) throws {
        var left = s
        while left > 0 { try checkInterrupt(); let d = min(left, 0.01); Thread.sleep(forTimeInterval: d); left -= d }
        try checkInterrupt()
    }

    // MARK: Entry point

    func run(_ method: String, _ p: [String: Any], completion: @escaping (Result<[String: Any], HandsError>) -> Void) {
        queue.async {
            let result: Result<[String: Any], HandsError>
            self.lock.lock()
            let bg = method.hasPrefix("act.skydive.") || method == "act.screenshot" ||
            (["act.window_frame", "act.window_tile"].contains(method) && p.bool("skydive") == true)
            let halted = bg && self.haltReason == .user ? nil : self.haltReason
            self.lock.unlock()
            if !self.enabled {
                result = .failure(HandsError(code: "disabled", message: "the user turned Genie's hands off"))
            } else if !AX.trusted {
                result = .failure(HandsError(code: "no_permission", message: "Accessibility permission not granted"))
            } else if halted != nil && method != "act.undo" {
                result = .failure(halted == .user ? .halted : .cancelled)
            } else {
                self.lock.lock(); self.busy = true; self.background = bg; self.interruptFlag = nil; self.lock.unlock()
                do { result = .success(try self.dispatch(method, p)) }
                catch let e as HandsError { result = .failure(e) }
                catch { result = .failure(HandsError(code: "error", message: "\(error)")) }
                self.lock.lock(); self.busy = false; self.background = false; self.interruptFlag = nil; self.lock.unlock()
                onMain {
                    Stage.shared.finishAction()
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
                        if !self.busy { Stage.shared.hideHand() }
                    }
                }
            }
            DispatchQueue.main.async { completion(result) }
        }
    }

    /// A user can take over between two RPCs, including during a group delay.
    private func checkGroup(_ p: [String: Any]) throws {
        guard let seq = p.str("group_input") else { return }
        try checkInterrupt()
        guard seq == String(physicalInput), enabled, !Router.screenLocked, !Synth.secureInputActive,
              let rawPID = p.int("expected_pid"), let pid = pid_t(exactly: rawPID),
              let rawWin = p.int("expected_win"), let win = CGWindowID(exactly: rawWin),
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              Windows.list(titles: false).first(where: { $0.pid == pid })?.id == win
        else { throw HandsError.interrupted }
        if let id = p.dict("target")?.str("el") {
            guard let el = AXRegistry.shared.get(id), AX.pid(el) == pid, Windows.windowId(for: el) == win,
                  AX.bool(el, kAXEnabledAttribute) != false else { throw HandsError.stale("group element") }
        }
    }

    private func dispatch(_ m: String, _ p: [String: Any]) throws -> [String: Any] {
        try checkGroup(p)
        if ["act.skydive.new_note", "act.skydive.pictures", "act.attach_picture", "act.web_aim", "act.web_commit", "act.finder_scroll", "act.safari"].contains(m) {
            let mode = ProcessInfo.processInfo.environment["GENIE_SKYDIVE"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
            guard !["", "off", "0", "false"].contains(mode), !mode.contains("dry-run") else {
                throw HandsError.bad("Skydive is disabled")
            }
        }
        if m == "act.web_commit" { return try commitWeb(p) }
        webAim = nil
        if m == "act.web_aim" { return try aimWeb(p) }
        if m == "act.safari" {
            if p.str("action") == "open" {
                safariPage = nil
                let input = physicalInput
                let guardInput = { [weak self] () throws -> Void in
                    guard let self, self.enabled, self.physicalInput == input else { throw HandsError.cancelled }
                    try self.checkInterrupt()
                }
                let receipt = try SafariPage.open(p, check: guardInput)
                guard let token = receipt.str("window"), let w = AXRegistry.shared.get(token) else { throw HandsError.cancelled }
                safariPage = SafariPage(pid: AX.pid(w), window: w, token: token, check: guardInput)
                return receipt
            }
            guard let page = safariPage, p.str("window") == page.token else { throw HandsError.cancelled }
            return try page.perform(p)
        }
        if m.hasPrefix("act.skydive.") { return try BackgroundHands.run(m, p, check: checkInterrupt) }
        if m == "act.attach_picture" { return try attachPicture(p) }
        switch m {
        case "act.click": return try click(p)
        case "act.move": return try move(p)
        case "act.hover": return try hover(p)
        case "act.drag": return try drag(p)
        case "act.scroll": return try scroll(p)
        case "act.finder_scroll": return try scrollFinder(p)
        case "act.type": return try type(p)
        case "act.key": return try key(p)
        case "act.press": return try press(p)
        case "act.set_value": return try setValue(p)
        case "act.window_focus": return try windowFocus(p)
        case "act.window_frame": return try windowFrame(p)
        case "act.window_tile": return try windowTile(p)
        case "act.window_min": return try windowMin(p)
        case "act.window_close": return try windowClose(p)
        case "act.window_fullscreen": return try windowFullscreen(p)
        case "act.screenshot": return try screenshot(p)
        case "act.open": return try open(p)
        case "act.undo": return try undo(p)
        default: throw HandsError.bad("unknown action \(m)")
        }
    }

    // MARK: Preview & motion

    private func target(_ p: [String: Any], _ key: String = "target") throws -> Target {
        guard let t = Target.parse(p[key]) else { throw HandsError.bad("missing or invalid \(key)") }
        return t
    }

    private func leadTime(_ p: [String: Any], near pt: CGPoint) -> Double {
        if let ms = p.num("lead_ms") { return ms / 1000 }
        if let last = lastActionPoint, last.distance(to: pt) < 220, CACurrentMediaTime() - lastActionTime < 2.5 { return 0.12 }
        return 0.35
    }

    /// Show intent: reticle on the target + ghost hand, then hold the lead time (user may abort).
    private func preview(_ t: Target, rect: CGRect, point: CGPoint?, lead: Double) throws {
        let style: Stage.FrameStyle
        switch t { case .window: style = .window; case .element, .focused, .caret: style = .element; default: style = .region }
        onMainSync {
            Stage.shared.makeRoom(for: rect, at: point, window: style == .window)
            if rect.width > 2 && rect.height > 2 {
                Stage.shared.frame("act", target: t, rect: rect, style: style, hue: Hue.tide, ttl: 2.5)
            }
            if let point { Stage.shared.hand(at: point, hue: Hue.tide) }
            Stage.shared.setMode(.working)
        }
        try wait(lead)
    }

    /// Moves the real cursor along a gentle curve (06 §5).
    private func glide(to dest: CGPoint, dragging: CGMouseButton? = nil, flags: CGEventFlags = [], show: Bool = true) throws {
        let start = Synth.cursor
        let d = start.distance(to: dest)
        movedCursor = true
        guard d > 1 else { Synth.move(to: dest, dragging: dragging, flags: flags); return }
        let dur = min(max(0.22 + Double(d) / 3000, 0.22), 0.5)
        let steps = max(Int(dur * 120), 8)
        let mid = CGPoint(x: (start.x + dest.x) / 2, y: (start.y + dest.y) / 2)
        let perp = CGPoint(x: -(dest.y - start.y) / d, y: (dest.x - start.x) / d)
        let ctrl = mid + perp * (d * CGFloat.random(in: 0.06...0.13) * (Bool.random() ? 1 : -1))
        for i in 1...steps {
            try checkInterrupt()
            let t = Ease.emerge(CGFloat(i) / CGFloat(steps))
            let u = 1 - t
            let p = CGPoint(x: u * u * start.x + 2 * u * t * ctrl.x + t * t * dest.x,
                            y: u * u * start.y + 2 * u * t * ctrl.y + t * t * dest.y)
            Synth.move(to: p, dragging: dragging, flags: flags)
            Thread.sleep(forTimeInterval: dur / Double(steps))
        }
        Synth.move(to: dest, dragging: dragging, flags: flags)
    }

    private func remember(_ pt: CGPoint) { lastActionPoint = pt; lastActionTime = CACurrentMediaTime() }

    private func observe() -> [String: Any] {
        var d: [String: Any] = [:]
        if let app = NSWorkspace.shared.frontmostApplication { d["front_app"] = app.localizedName ?? "" }
        if let f = AX.focusedElement() {
            var fd = AX.describe(f)
            fd.removeValue(forKey: "actions")
            d["focused"] = fd
        }
        return d
    }

    private func flags(_ p: [String: Any]) -> CGEventFlags {
        guard let mods = p["modifiers"] as? [String] else { return [] }
        return Synth.parse(mods.joined(separator: "+") + "+a")?.flags ?? []
    }

    // MARK: Mouse actions

    // Chrome's toolbar, tab strip and page zoom vary. Resolve the visible AXWebArea in
    // global screen points, with a hit test at both ends of the glide. No guessed offset.
    private func webArea(_ pid: pid_t, _ win: CGWindowID, at hit: CGPoint? = nil) throws -> CGRect {
        let windows = Windows.list(titles: false).filter { $0.pid == pid }
        guard !Router.screenLocked, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              windows.count == 1, let w = windows.first, w.id == win, w.bundleId == "com.google.Chrome",
              Windows.window(at: hit ?? w.frame.center)?.id == win,
              let el = AX.element(at: hit ?? w.frame.center), AX.pid(el) == pid,
              Windows.windowId(for: el) == win else { throw HandsError.stale("Chrome window") }
        var node: AXUIElement? = el
        var area: CGRect?
        for _ in 0..<48 {
            guard let e = node else { break }
            let role = AX.string(e, kAXRoleAttribute)
            if role == kAXWindowRole { break }
            if role == "AXWebArea" { area = AX.frame(e) }
            node = AX.element(e, kAXParentAttribute)
        }
        guard let area, area.width > 0, area.height > 0, w.frame.insetBy(dx: -2, dy: -2).contains(area),
              area.contains(hit ?? w.frame.center) else { throw HandsError.stale("Chrome content") }
        return area
    }

    private func aimWeb(_ p: [String: Any]) throws -> [String: Any] {
        let input = physicalInput
        guard let n = p.int("pid"), let pid = pid_t(exactly: n), pid > 0,
              let i = p.int("win"), let win = CGWindowID(exactly: i),
              let size = CGPoint(json: p["size"]), size.x > 0, size.y > 0,
              let css = CGPoint(json: p["point"]), css.x >= 0, css.y >= 0, css.x < size.x, css.y < size.y
        else { throw HandsError.bad("invalid Chrome target") }
        let area = try webArea(pid, win)
        let scale = area.width / size.x
        guard abs(size.y * scale - area.height) <= max(3, scale * 2) else { throw HandsError.stale("viewport") }
        let point = area.origin + css * scale
        onMainSync { Stage.shared.protect(.init(CGRect(origin: point, size: .zero))) }
        guard area == (try webArea(pid, win, at: point)) else { throw HandsError.stale("hit") }
        let mark = CGRect(x: point.x - 15, y: point.y - 15, width: 30, height: 30)
        try preview(.rect(mark), rect: mark, point: point, lead: 0.10)
        try glide(to: point)
        try wait(0.025)
        let id = UUID().uuidString
        webAim = WebAim(id: id, pid: pid, window: win, viewport: area, point: point, time: CACurrentMediaTime(), input: input)
        Log.info("Hands web aim ready")
        return ["ok": true, "aim": id]
    }

    private func commitWeb(_ p: [String: Any]) throws -> [String: Any] {
        let pending = webAim
        webAim = nil
        guard let a = pending, p.str("aim") == a.id, CACurrentMediaTime() - a.time < 1,
              try webArea(a.pid, a.window, at: a.point) == a.viewport,
              Synth.cursor.distance(to: a.point) <= 2, !Router.screenLocked else { throw HandsError.stale("Chrome aim") }
        guard a.input == physicalInput else { throw HandsError.interrupted }
        try checkInterrupt()
        if let dy = p.int("dy") {
            guard (-4000...4000).contains(dy), dy != 0 else { throw HandsError.bad("wheel delta") }
            onMainSync { Stage.shared.glyph("scroll", text: dy > 0 ? "↓" : "↑", center: a.point + CGPoint(x: 28, y: 0), cell: 3, hue: Hue.tide, ttl: 0.9) }
            try checkInterrupt()
            Synth.scroll(dx: 0, dy: Int32(-dy))
            Log.info("Hands web wheel dispatched")
        } else {
            Synth.button(true, at: a.point)
            Thread.sleep(forTimeInterval: 0.035)
            Synth.button(false, at: a.point)
            onMain { Stage.shared.ripple(at: a.point) }
            Log.info("Hands web click dispatched")
        }
        remember(a.point)
        return ["ok": true, "dispatched": true]
    }

    /// Only the native Skydive path supplies a window binding. Validate *before* the
    /// preview as well as at dispatch. A stale AX row can be on another display.
    private func checkAim(_ p: [String: Any], _ t: Target, _ rect: CGRect, _ pt: CGPoint,
                          landed: Bool) throws -> AXUIElement? {
        guard p.bool("skydive") == true else { return nil }
        guard let pid = p.int("expected_pid"), let win = p.int("expected_win") else { throw HandsError.stale("wrong_window") }
        func miss(_ reason: String) -> HandsError {
            Log.info("Hands aim rejected win=\(win) reason=\(reason) landed=\(landed) point=\(pt.jsonArray) pointer=\(Synth.cursor.jsonArray)")
            return .stale(reason)
        }
        guard !Router.screenLocked, enabled, let app = NSWorkspace.shared.frontmostApplication, Int(app.processIdentifier) == pid,
              let w = Windows.window(at: pt), Int(w.pid) == pid, Int(w.id) == win else { throw miss("wrong_window") }
        guard t.resolve() == rect, rect.isEmpty ? pt == rect.origin : rect.contains(pt) else { throw miss("target_moved") }
        if let expected = CGPoint(json: p["expected_point"]), pt.distance(to: expected) > 1 { throw miss("target_moved") }
        let hit = AX.element(at: pt)
        if let hit, AX.pid(hit) != pid { throw miss("covered") }
        if case .element(let h) = t {
            guard let el = AXRegistry.shared.get(h), AX.pid(el) == pid, AX.bool(el, kAXEnabledAttribute) != false,
                  let clip = AX.viewport(of: el), clip.contains(pt) else { throw miss("outside_view") }
            guard let hit, AX.matchesHit(hit, target: el) else { throw miss("different_control") }
        }
        if landed && Synth.cursor.distance(to: pt) > 2 { throw miss("pointer_missed") }
        return hit
    }

    private func click(_ p: [String: Any]) throws -> [String: Any] {
        let t = try target(p)
        guard let rect = t.resolve() else { throw HandsError.stale() }
        let pt = CGPoint(json: p["at"]) ?? rect.center
        let button: CGMouseButton = p.str("button") == "right" ? .right : .left
        let count = max(1, min(p.int("count") ?? 1, 3))
        let fl = flags(p)
        // The orb has a real hit panel. Move it before AX checks who owns the click.
        if p.bool("skydive") == true { onMainSync { Stage.shared.protect(.init(rect, at: pt)) } }
        let initial = try checkAim(p, t, rect, pt, landed: false)
        try preview(t, rect: rect, point: pt, lead: leadTime(p, near: pt))
        try glide(to: pt)
        if p.bool("skydive") == true {
            try wait(0.02)
            let landed = try checkAim(p, t, rect, pt, landed: true)
            if let initial, landed.map({ AX.matchesHit($0, target: initial) }) != true {
                throw HandsError.stale("different_control")
            }
        }
        try checkInterrupt()
        for i in 1...count {
            Synth.button(true, at: pt, button: button, clickState: Int64(i), flags: fl)
            Thread.sleep(forTimeInterval: 0.035)
            Synth.button(false, at: pt, button: button, clickState: Int64(i), flags: fl)
            if i < count { Thread.sleep(forTimeInterval: 0.07) }
        }
        onMain { Stage.shared.ripple(at: pt) }
        if p.bool("skydive") == true { Log.info("Hands native click dispatched win=\(p.int("expected_win") ?? 0) point=\(pt.jsonArray) count=\(count)") }
        remember(pt)
        Thread.sleep(forTimeInterval: p.bool("skydive") == true ? 0.065 : 0.18)
        return ["ok": true, "point": pt.jsonArray, "observed": observe()]
    }

    private func move(_ p: [String: Any]) throws -> [String: Any] {
        let t = try target(p)
        guard let pt = CGPoint(json: p["at"]) ?? t.resolvePoint() else { throw HandsError.stale() }
        onMainSync {
            Stage.shared.protect(.init(CGRect(origin: pt, size: .zero)))
            Stage.shared.hand(at: pt)
        }
        try glide(to: pt)
        remember(pt)
        return ["ok": true, "point": pt.jsonArray]
    }

    private func hover(_ p: [String: Any]) throws -> [String: Any] {
        var r = try move(p)
        try wait((p.num("dwell_ms") ?? 600) / 1000)
        r["observed"] = observe()
        return r
    }

    /// This drag uses the real cursor, so it deliberately retains Hands' normal interruption rules.
    private func attachPicture(_ p: [String: Any]) throws -> [String: Any] {
        let (id, finder, source) = try window(p)
        let (dest, notes, target) = try window(p, "note_win")
        guard finder.bundleId == "com.apple.finder", notes.bundleId == "com.apple.Notes",
              Int(finder.pid) == p.int("pid"), Int(notes.pid) == p.int("note_pid"),
              let key = p.str("editor"), let editor = AXRegistry.shared.get(key),
              let expected = p.str("expected"), !expected.isEmpty,
              let before = AX.frame(source), let other = AX.frame(target) else { throw HandsError.stale() }
        func pinned() -> Bool {
            Windows.windowId(for: editor) == dest && AX.pid(editor) == notes.pid &&
            AX.string(editor, kAXRoleAttribute) == "AXTextArea" && AX.string(editor, kAXValueAttribute) == expected &&
            ["Pictures", "图片"].contains(AX.string(source, kAXTitleAttribute) ?? "") &&
            NSWorkspace.shared.frontmostApplication?.processIdentifier == finder.pid
        }
        guard pinned() else { throw HandsError.stale() }
        let overlap = before.intersects(other)
        if overlap, let screen = Geo.screen(for: before) {
            let bounds = Geo.visibleFrame(of: screen)
            if let left = Hands.layoutRect("left", in: bounds), let right = Hands.layoutRect("right", in: bounds) {
                AX.setSize(source, left.size); AX.setPosition(source, left.origin)
                AX.setSize(target, right.size); AX.setPosition(target, right.origin)
            }
        }
        defer {
            if overlap {
                for (win, frame) in [(source, before), (target, other)] {
                    AX.setPosition(win, frame.origin); AX.setSize(win, frame.size); AX.setPosition(win, frame.origin)
                }
            }
        }
        try wait(0.18)
        guard let frame = AX.frame(editor) else { throw HandsError.stale() }
        let end = CGPoint(x: frame.midX, y: frame.maxY - 30)
        var items = [source]
        var start: CGPoint?
        var filename = ""
        for i in 0..<600 {
            guard i < items.count else { break }
            try checkInterrupt()
            let e = items[i]
            if let box = AX.frame(e), ["AXStaticText", "AXTextField", "AXImage"].contains(AX.string(e, kAXRoleAttribute) ?? "") {
                let name = AX.string(e, kAXValueAttribute) ?? AX.label(e)
                if ["png", "jpg", "jpeg", "heic", "webp"].contains((name as NSString).pathExtension.lowercased()),
                   Windows.window(at: box.center)?.id == id, let hit = AX.element(at: box.center),
                   CFEqual(hit, e), AX.bool(e, kAXSelectedAttribute) != true {
                    start = box.center; filename = name; break
                }
            }
            items.append(contentsOf: AX.children(e).prefix(200))
        }
        guard let start else { throw HandsError.stale("visible image") }
        onMainSync { Stage.shared.protect(.init(CGRect(origin: end, size: .zero), from: start)) }
        try glide(to: start)
        guard pinned(), Windows.window(at: start)?.id == id, Windows.window(at: end)?.id == dest,
              let hit = AX.element(at: start), (AX.string(hit, kAXValueAttribute) ?? AX.label(hit)) == filename,
              let area = AX.element(at: end), CFEqual(area, editor) else { throw HandsError.stale() }
        var parent: AXUIElement? = hit
        for _ in 0..<12 {
            guard let e = parent, !CFEqual(e, source) else { break }
            if let selection = AX.attr(e, kAXSelectedChildrenAttribute) as? [AXUIElement], selection.count > 1 {
                throw HandsError.stale("multiple selection")
            }
            parent = AX.element(e, kAXParentAttribute)
        }
        try checkInterrupt()
        Synth.button(true, at: start, flags: [.maskAlternate])
        do {
            try wait(0.09)
            try glide(to: end, dragging: .left, flags: [.maskAlternate])
            guard pinned(), Windows.window(at: end)?.id == dest,
                  let hit = AX.element(at: end), CFEqual(hit, editor) else { throw HandsError.stale() }
        } catch {
            if let escape = Synth.parse("escape") { try? BackgroundHands.post(finder.pid, code: escape.code, flags: []) }
            Synth.button(false, at: Synth.cursor, flags: [.maskAlternate]); throw error
        }
        Synth.button(false, at: end, flags: [.maskAlternate])
        for _ in 0..<24 {
            try wait(0.08)
            if let value = AX.string(editor, kAXValueAttribute), value.contains("\u{fffc}"),
               value.replacingOccurrences(of: "\u{fffc}", with: "").trimmingCharacters(in: .newlines) == expected,
               Windows.windowId(for: editor) == dest { return ["ok": true, "verified": true] }
        }
        throw HandsError.stale("attachment readback")
    }

    private func drag(_ p: [String: Any]) throws -> [String: Any] {
        let from = try target(p, "from"), to = try target(p, "to")
        guard let a = from.resolvePoint(), let b = to.resolvePoint() else { throw HandsError.stale() }
        let fl = flags(p)
        onMainSync {
            Stage.shared.protect(.init(CGRect(origin: b, size: .zero), from: a))
            let n = max(Int(a.distance(to: b) / 14), 4)
            let pts = (0...n).map { a + (b - a) * (CGFloat($0) / CGFloat(n)) }
            Stage.shared.dust.set("g:trail", points: pts, hue: Hue.tide, size: 2.6, ttl: 1.6)
            Stage.shared.hand(at: a, hue: Hue.tide)
            Stage.shared.wake()
        }
        try wait(leadTime(p, near: a))
        try glide(to: a)
        Synth.button(true, at: a, flags: fl)
        Thread.sleep(forTimeInterval: 0.08)
        do {
            try glide(to: b, dragging: .left, flags: fl)
            Thread.sleep(forTimeInterval: 0.06)
        } catch {
            Synth.button(false, at: Synth.cursor, flags: fl)   // never leave the button stuck down
            throw error
        }
        Synth.button(false, at: b, flags: fl)
        onMain { Stage.shared.hand(at: b, hue: Hue.tide); Stage.shared.ripple(at: b) }
        remember(b)
        return ["ok": true, "from": a.jsonArray, "to": b.jsonArray, "observed": observe()]
    }

    /// Finder directory exploration uses a pinned scrollbar, never the global mouse wheel.
    private func scrollFinder(_ p: [String: Any]) throws -> [String: Any] {
        let input = physicalInput
        var dispatched = false
        guard let pid = p.int("pid").flatMap({ pid_t(exactly: $0) }), pid > 0,
              let id = p.int("win").flatMap({ CGWindowID(exactly: $0) }), id > 0,
              let title = p.str("title"), let dy = p.num("dy"), dy.isFinite,
              abs(dy) >= 1 || (dy == 0 && p.bool("snapshot") == true),
              let w = Windows.info(id), w.bundleId == "com.apple.finder", w.pid == pid, w.title == title,
              let window = Windows.axWindow(pid: pid, frame: w.frame),
              AX.string(window, kAXRoleAttribute) == kAXWindowRole else { throw HandsError.stale("Finder window") }
        let app = AX.app(pid)
        let document = AX.string(window, kAXDocumentAttribute)
        func validate() throws {
            try checkInterrupt()
            guard enabled, physicalInput == input, !Router.screenLocked,
                  NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
                  Windows.frame(of: id) == w.frame,
                  let focused = AX.element(app, kAXFocusedWindowAttribute), CFEqual(focused, window),
                  AX.string(window, kAXTitleAttribute) == title, AX.string(window, kAXDocumentAttribute) == document,
                  !AX.children(window).contains(where: { AX.string($0, kAXRoleAttribute) == kAXSheetRole })
            else { throw FinderScroll.Failure.changed }
        }
        do {
            try validate()
            let file = try FinderScroll.locate(in: window)
            if let handle = p.str("el") {
                guard let element = AXRegistry.shared.get(handle), AX.pid(element) == pid,
                      let owner = AX.window(of: element), CFEqual(owner, window) else { throw HandsError.stale("Finder element") }
            }
            if let owner = p.str("content") {
                let initial = try file.snapshot()
                guard let pinned = AXRegistry.shared.get(owner), CFEqual(pinned, file.content),
                      initial.travel == p.num("travel"), initial.viewport == CGRect(json: p["viewport"]),
                      initial.before == p.num("position") else { throw FinderScroll.Failure.changed }
            }
            let movement: FinderScroll.Movement
            if dy == 0 {
                movement = try file.snapshot()
            } else {
                movement = try file.scroll(dy: dy, validate: validate)
                dispatched = true
            }
            let lines = AX.tree(file.content, maxNodes: 300, viewport: movement.viewport)
            try validate()
            let latest = try file.snapshot()
            guard latest.viewport == movement.viewport, latest.after == movement.after, latest.travel == movement.travel
            else { throw FinderScroll.Failure.changed }
            if dispatched {
                onMainSync {
                    let frame = movement.viewport
                    Stage.shared.frame("act", target: .rect(frame), rect: frame, style: .region, hue: Hue.tide, ttl: 0.65)
                    Stage.shared.glyph("scroll", text: dy < 0 ? "↓" : "↑", center: frame.center, cell: 3, hue: Hue.tide, ttl: 0.65)
                }
            }
            return ["ok": true, "verified": true, "moved": dispatched, "pid": Int(pid), "win": Int(id), "view": file.view,
                    "content": AXRegistry.shared.register(file.content), "fits": movement.travel <= 2,
                    "before": movement.before, "after": movement.after, "content_dy": movement.contentDY,
                    "top": movement.top, "bottom": movement.bottom, "travel": movement.travel,
                    "viewport": movement.viewport.jsonArray, "lines": lines, "truncated": lines.count == 300]
        } catch let failure as FinderScroll.Failure {
            switch failure {
            case .unavailable: throw HandsError(code: "finder_area", message: "Finder content unavailable")
            case .top, .bottom, .fits: throw HandsError(code: "finder_\(failure)", message: "No further scrolling")
            case .changed where !dispatched: throw HandsError.stale("Finder context")
            case .changed, .unverified: throw HandsError(code: "not_verified", message: "Finder scroll did not verify")
            }
        } catch let error as HandsError where error.code == "interrupted" {
            // Brain normally retries interrupted actions after resume. A scroll can already
            // have committed when the user intervenes, so don't replay it on a new view.
            throw HandsError.cancelled
        }
    }

    private func scroll(_ p: [String: Any]) throws -> [String: Any] {
        let t = try target(p)
        guard let rect = t.resolve() else { throw HandsError.stale() }
        let pt = rect.center
        let dx = p.num("dx") ?? 0, dy = p.num("dy") ?? 0
        let fast = p.bool("skydive") == true
        if fast && !(abs(dx) <= 1_000_000 && abs(dy) <= 1_000_000 && max(abs(dx), abs(dy)) >= 1) {
            throw HandsError.bad("invalid scroll amount")
        }
        let delta = abs(dy) >= abs(dx) ? dy : dx
        onMainSync { Stage.shared.protect(.init(rect, at: pt)) }
        let hit = try checkAim(p, t, rect, pt, landed: false)
        let initial = hit.flatMap { ScrollEvidence.find(at: $0, vertical: abs(dy) >= abs(dx)) }
        if initial?.atLimit(delta) == true { throw HandsError.stale("scroll_limit") }
        onMainSync {
            let down = dy < 0
            if p.bool("skydive") == true { Stage.shared.hand(at: pt, hue: Hue.tide) }
            Stage.shared.glyph("scroll", text: down ? "↓" : "↑", center: CGPoint(x: pt.x + 28, y: pt.y), cell: 3, hue: Hue.tide, ttl: 0.9)
        }
        if Synth.cursor.distance(to: pt) > (fast ? 2 : 4) { try glide(to: pt) }
        let landed = try checkAim(p, t, rect, pt, landed: true)
        let evidence = landed.flatMap { ScrollEvidence.find(at: $0, vertical: abs(dy) >= abs(dx)) }
        if initial == nil && evidence != nil { throw HandsError.stale("target_moved") }
        if let initial {
            guard let evidence, CFEqual(initial.area, evidence.area), initial.frame == evidence.frame,
                  initial.value == evidence.value else { throw HandsError.stale("target_moved") }
        }
        if evidence?.atLimit(delta) == true { throw HandsError.stale("scroll_limit") }
        let steps = fast ? min(5, Int(abs(delta))) : 14
        for i in 0..<steps {
            do { try checkInterrupt() } catch where fast && i > 0 { throw HandsError.cancelled }
            Synth.scroll(dx: Int32(dx / Double(steps)), dy: Int32(dy / Double(steps)))
            Thread.sleep(forTimeInterval: fast ? 0.009 : 0.014)
        }
        remember(pt)
        if fast {
            var result: [String: Any] = ["ok": true, "point": pt.jsonArray, "dispatched": true]
            if let evidence {
                result["viewport"] = evidence.frame.jsonArray
                for _ in 0..<4 {
                    Thread.sleep(forTimeInterval: 0.035)
                    do { try checkInterrupt() } catch { throw HandsError.cancelled }
                    guard let w = Windows.window(at: pt), Int(w.id) == p.int("expected_win"),
                          Int(w.pid) == p.int("expected_pid"), NSWorkspace.shared.frontmostApplication?.processIdentifier == w.pid,
                          !Router.screenLocked, Synth.cursor.distance(to: pt) <= 2, AX.frame(evidence.area) == evidence.frame
                    else { throw HandsError(code: "not_verified", message: "Scroll target changed after dispatch") }
                    if let movement = evidence.receipt(delta) {
                        result.merge(movement) { _, new in new }
                        result["verified"] = true
                        break
                    }
                }
            }
            return result
        }
        return ["ok": true]
    }

    // MARK: Keyboard actions

    private func focusIfNeeded(_ p: [String: Any]) throws {
        guard p["target"] != nil else { return }
        let t = try target(p)
        if case .element(let h) = t, let el = AXRegistry.shared.get(h) {
            if AX.bool(el, kAXFocusedAttribute) == true { return }
            guard let rect = AX.frame(el) else { throw HandsError.stale() }
            try preview(t, rect: rect, point: rect.center, lead: leadTime(p, near: rect.center))
            if !AX.set(el, kAXFocusedAttribute, kCFBooleanTrue) {
                try glide(to: rect.center)
                Synth.button(true, at: rect.center); Thread.sleep(forTimeInterval: 0.03); Synth.button(false, at: rect.center)
            }
            Thread.sleep(forTimeInterval: 0.12)
            remember(rect.center)
        } else if let rect = t.resolve() {
            try preview(t, rect: rect, point: rect.center, lead: leadTime(p, near: rect.center))
            try glide(to: rect.center)
            Synth.button(true, at: rect.center); Thread.sleep(forTimeInterval: 0.03); Synth.button(false, at: rect.center)
            Thread.sleep(forTimeInterval: 0.12)
            remember(rect.center)
        }
    }

    private func type(_ p: [String: Any]) throws -> [String: Any] {
        guard let text = p.str("text"), !text.isEmpty else { throw HandsError.bad("text is required") }
        try focusIfNeeded(p)
        if Synth.secureInputActive || AX.focusedElement().flatMap({ AX.string($0, kAXSubroleAttribute) }) == "AXSecureTextField" {
            throw HandsError(code: "refused", message: "a password field has focus; Genie never types into password fields")
        }
        let caret = AX.caretRect()
        onMainSync {
            Stage.shared.protect(caret.map { .init($0) })
            Stage.shared.setMode(.working)
        }
        let usePaste = text.count > 40 || p.bool("paste") == true
        if usePaste {
            let saved: [NSPasteboardItem] = onMainSync {
                let pb = NSPasteboard.general
                let items = pb.pasteboardItems?.map { item -> NSPasteboardItem in
                    let copy = NSPasteboardItem()
                    for t in item.types { if let d = item.data(forType: t) { copy.setData(d, forType: t) } }
                    return copy
                } ?? []
                pb.clearContents(); pb.setString(text, forType: .string)
                return items
            }
            sparkle(caret)
            try pressCombo(Synth.parse("cmd+v")!)
            Thread.sleep(forTimeInterval: 0.35)
            onMainSync { let pb = NSPasteboard.general; pb.clearContents(); if !saved.isEmpty { pb.writeObjects(saved) } }
        } else {
            var i = 0
            for ch in text {
                try checkInterrupt()
                if ch == "\n" { Synth.key(CGKeyCode(36), down: true); Synth.key(CGKeyCode(36), down: false) }
                else { Synth.unicode(String(ch)) }
                if i % 6 == 0 { sparkle(i % 24 == 0 ? AX.caretRect() ?? caret : caret) }
                i += 1
                Thread.sleep(forTimeInterval: Double.random(in: 0.012...0.028))
            }
        }
        Thread.sleep(forTimeInterval: 0.1)
        return ["ok": true, "chars": text.count, "mode": usePaste ? "paste" : "keys", "observed": observe()]
    }

    private func sparkle(_ caret: CGRect?) {
        guard let c = caret else { return }
        onMain {
            let x = c.maxX + 3
            let pts = [CGPoint(x: x, y: c.minY + 2), CGPoint(x: x + 4, y: c.midY), CGPoint(x: x, y: c.maxY - 2)]
            Stage.shared.dust.set("g:caret", points: pts, hue: Hue.tide, size: 2.4, ttl: 0.5, spawnInPlace: true, release: .fade)
            Stage.shared.wake()
        }
    }

    private func pressCombo(_ c: Synth.Combo) throws {
        var held: CGEventFlags = []
        let order: [(CGKeyCode, CGEventFlags)] = c.modifierCodes.map { code in
            switch Int(code) {
            case 55: return (code, .maskCommand)
            case 56: return (code, .maskShift)
            case 58: return (code, .maskAlternate)
            default: return (code, .maskControl)
            }
        }
        for (code, f) in order { held.insert(f); Synth.key(code, down: true, flags: held) }
        Synth.key(c.code, down: true, flags: c.flags)
        Thread.sleep(forTimeInterval: 0.02)
        Synth.key(c.code, down: false, flags: c.flags)
        for (code, f) in order.reversed() { held.remove(f); Synth.key(code, down: false, flags: held) }
    }

    private func key(_ p: [String: Any]) throws -> [String: Any] {
        guard let combo = p.str("combo"), let c = Synth.parse(combo) else { throw HandsError.bad("unknown key combo") }
        try focusIfNeeded(p)
        let times = max(1, min(p.int("repeat") ?? 1, 40))
        let caret = AX.caretRect()
        let near = caret.map { CGPoint(x: $0.maxX, y: $0.maxY) } ?? Synth.cursor
        onMainSync {
            Stage.shared.protect(caret.map { .init($0) })
            Stage.shared.keycap(combo, near: near)
            Stage.shared.setMode(.working)
        }
        if p.str("group_input") != nil, times == 1 {
            // Keep the key-down/up interval; skip the standalone preview and settle pauses.
            try checkGroup(p)
            try pressCombo(c)
            try wait(0.025)
        } else {
            try wait(c.flags.isEmpty ? 0.05 : 0.18)
            for _ in 0..<times { try checkInterrupt(); try pressCombo(c); Thread.sleep(forTimeInterval: 0.04) }
            Thread.sleep(forTimeInterval: 0.12)
        }
        return ["ok": true, "observed": observe()]
    }

    // MARK: Element actions

    private func element(_ p: [String: Any]) throws -> (String, AXUIElement) {
        guard case .element(let h) = try target(p), let el = AXRegistry.shared.get(h) else {
            throw HandsError.bad("target must be an element handle {\"el\": \"el_N\"}")
        }
        return (h, el)
    }

    private func press(_ p: [String: Any]) throws -> [String: Any] {
        let t = try target(p)
        guard case .element(let h) = t, let el = AXRegistry.shared.get(h) else { return try click(p) }
        guard let rect = AX.frame(el) else { throw HandsError.stale("element") }
        try preview(t, rect: rect, point: rect.center, lead: leadTime(p, near: rect.center))
        let acts = AX.actions(el)
        if p.bool("show_menu") == true, acts.contains("AXShowMenu"), AX.perform(el, "AXShowMenu") {
            // a menu item that owns a submenu needs AXShowMenu to open it; AXPress alone often just
            // highlights/closes it
            onMain { Stage.shared.ripple(at: rect.center) }
            remember(rect.center)
            Thread.sleep(forTimeInterval: 0.18)
            return ["ok": true, "via": "ax_show_menu", "observed": observe()]
        }
        let action = acts.contains(kAXPressAction) ? kAXPressAction : (acts.contains("AXConfirm") ? "AXConfirm" : nil)
        if p.str("group_input") != nil {
            try checkGroup(p)
            guard AX.frame(el) == rect, let action, AX.perform(el, action)
            else { throw HandsError.stale("group element") }
            onMain { Stage.shared.ripple(at: rect.center) }
            remember(rect.center)
            try wait(0.035)
            return ["ok": true, "via": "ax"]
        }
        if let action, AX.perform(el, action) {
            onMain { Stage.shared.ripple(at: rect.center) }
            remember(rect.center)
            Thread.sleep(forTimeInterval: 0.18)
            return ["ok": true, "via": "ax", "observed": observe()]
        }
        // Fallback: real click.
        try glide(to: rect.center)
        Synth.button(true, at: rect.center); Thread.sleep(forTimeInterval: 0.035); Synth.button(false, at: rect.center)
        onMain { Stage.shared.ripple(at: rect.center) }
        remember(rect.center)
        Thread.sleep(forTimeInterval: 0.18)
        return ["ok": true, "via": "click", "observed": observe()]
    }

    private func setValue(_ p: [String: Any]) throws -> [String: Any] {
        let (h, el) = try element(p)
        guard let text = p.str("text") else { throw HandsError.bad("text is required") }
        if AX.string(el, kAXSubroleAttribute) == "AXSecureTextField" {
            throw HandsError(code: "refused", message: "Genie never writes into password fields")
        }
        guard let rect = AX.frame(el) else { throw HandsError.stale("element") }
        try preview(.element(h), rect: rect, point: nil, lead: leadTime(p, near: rect.center))
        try checkGroup(p)
        let old = AX.string(el, kAXValueAttribute)
        let role = AX.string(el, kAXRoleAttribute) ?? ""
        var numeric: Double? = nil
        if role == "AXSlider" || role == "AXIncrementor",
           let d = Double(text.trimmingCharacters(in: .whitespaces)) {
            // sliders take a numeric AXValue; a string fails with -25205
            numeric = d
            guard AX.set(el, kAXValueAttribute, NSNumber(value: d)) else {
                if p.str("group_input") != nil { throw HandsError.stale("group value") }
                return try type(p)   // fall back to typing
            }
        } else {
            guard AX.set(el, kAXValueAttribute, text as CFString) else {
                if p.str("group_input") != nil { throw HandsError.stale("group value") }
                return try type(p)   // fall back to typing
            }
        }
        Thread.sleep(forTimeInterval: 0.08)
        let now = AX.string(el, kAXValueAttribute)
        if let old { journal.append(JournalEntry(desc: "set value of \(h)") { _ = AX.set(el, kAXValueAttribute, old as CFString) }) }
        onMain { Stage.shared.underline("act-u", target: .element(h), rect: rect, hue: Hue.tide, ttl: 1.2) }
        if let n = numeric, let v = AX.attr(el, kAXValueAttribute) as? NSNumber {
            return ["ok": true, "verified": abs(v.doubleValue - n) < 0.01, "value": v.doubleValue]
        }
        return ["ok": true, "verified": now == text]
    }

    // MARK: Windows

    private func window(_ p: [String: Any], _ key: String = "win") throws -> (CGWindowID, WinInfo, AXUIElement) {
        var id: CGWindowID?
        if let n = p.int(key) { id = CGWindowID(n) }
        else if case .window(let w)? = Target.parse(p["target"]) { id = w }
        else if case .element(let h)? = Target.parse(p["target"]), let el = AXRegistry.shared.get(h) { id = Windows.windowId(for: el) }
        guard let id, let info = Windows.info(id) else { throw HandsError.stale("window") }
        let pinned = p.dict("expected_windows")?[String(id)] as? [String: Any]
        if let pinned, pinned.int("pid") != Int(info.pid) || pinned.str("title") != info.title {
            throw HandsError.stale("document window")
        }
        guard let ax = pinned != nil ? Windows.layoutWindow(info) : Windows.axWindow(pid: info.pid, frame: info.frame) else {
            throw HandsError(code: "no_ax_window", message: "window \(id) is not controllable via Accessibility")
        }
        return (id, info, ax)
    }

    private func activate(_ pid: pid_t, window ax: AXUIElement) {
        let app = AX.app(pid)
        AX.set(app, kAXFrontmostAttribute, kCFBooleanTrue)
        NSRunningApplication(processIdentifier: pid)?.activate(options: [])
        AX.set(ax, kAXMainAttribute, kCFBooleanTrue)
        AX.perform(ax, kAXRaiseAction)
    }

    private func windowFocus(_ p: [String: Any]) throws -> [String: Any] {
        let (id, info, ax) = try window(p)
        try preview(.window(id), rect: info.frame, point: nil, lead: 0.18)
        if AX.bool(ax, kAXMinimizedAttribute) == true { AX.set(ax, kAXMinimizedAttribute, kCFBooleanFalse) }
        activate(info.pid, window: ax)
        Thread.sleep(forTimeInterval: 0.2)
        return ["ok": true, "observed": observe()]
    }

    static func layoutRect(_ name: String, in v: CGRect) -> CGRect? {
        let g: CGFloat = 8
        let r = v.insetBy(dx: g, dy: g)
        let hw = (r.width - g) / 2, hh = (r.height - g) / 2, tw = (r.width - 2 * g) / 3
        switch name {
        case "left", "left-half": return CGRect(x: r.minX, y: r.minY, width: hw, height: r.height)
        case "right", "right-half": return CGRect(x: r.minX + hw + g, y: r.minY, width: hw, height: r.height)
        case "top", "top-half": return CGRect(x: r.minX, y: r.minY, width: r.width, height: hh)
        case "bottom", "bottom-half": return CGRect(x: r.minX, y: r.minY + hh + g, width: r.width, height: hh)
        case "top-left": return CGRect(x: r.minX, y: r.minY, width: hw, height: hh)
        case "top-right": return CGRect(x: r.minX + hw + g, y: r.minY, width: hw, height: hh)
        case "bottom-left": return CGRect(x: r.minX, y: r.minY + hh + g, width: hw, height: hh)
        case "bottom-right": return CGRect(x: r.minX + hw + g, y: r.minY + hh + g, width: hw, height: hh)
        case "left-third": return CGRect(x: r.minX, y: r.minY, width: tw, height: r.height)
        case "center-third": return CGRect(x: r.minX + tw + g, y: r.minY, width: tw, height: r.height)
        case "right-third": return CGRect(x: r.minX + 2 * (tw + g), y: r.minY, width: tw, height: r.height)
        case "left-two-thirds": return CGRect(x: r.minX, y: r.minY, width: 2 * tw + g, height: r.height)
        case "right-two-thirds": return CGRect(x: r.minX + tw + g, y: r.minY, width: 2 * tw + g, height: r.height)
        case "maximize", "fill", "full": return r
        case "center": return CGRect(x: r.midX - r.width * 0.32, y: r.midY - r.height * 0.36, width: r.width * 0.64, height: r.height * 0.72)
        default: return nil
        }
    }

    /// Animated move/resize with a dotted preview of the destination.
    private func animateFrame(_ ax: AXUIElement, from: CGRect, to dest: CGRect, key: String) throws -> CGRect {
        onMainSync { Stage.shared.ghostFrame(key, rect: dest) }
        try wait(0.28)
        let steps = 12
        for i in 1...steps {
            try checkInterrupt()
            let t = Ease.inOut(CGFloat(i) / CGFloat(steps))
            let r = CGRect(x: from.minX + (dest.minX - from.minX) * t, y: from.minY + (dest.minY - from.minY) * t,
                           width: from.width + (dest.width - from.width) * t, height: from.height + (dest.height - from.height) * t)
            AX.setPosition(ax, r.origin)
            AX.setSize(ax, r.size)
            Thread.sleep(forTimeInterval: 0.018)
        }
        AX.setSize(ax, dest.size); AX.setPosition(ax, dest.origin); AX.setSize(ax, dest.size)
        Thread.sleep(forTimeInterval: 0.08)
        onMain { Stage.shared.dust.release("gf:\(key)"); Stage.shared.wake() }
        return AX.frame(ax) ?? dest
    }

    private func windowFrame(_ p: [String: Any]) throws -> [String: Any] {
        let (id, info, ax) = try window(p)
        let screen = Geo.screen(for: info.frame) ?? NSScreen.screens[0]
        let visible = Geo.visibleFrame(of: screen)
        var dest: CGRect
        if let r = CGRect(json: p["frame"]) { dest = r }
        else if let l = p.str("layout"), let r = Hands.layoutRect(l, in: visible) { dest = r }
        else { throw HandsError.bad("need frame [x,y,w,h] or layout") }
        if AX.bool(ax, kAXMinimizedAttribute) == true { AX.set(ax, kAXMinimizedAttribute, kCFBooleanFalse) }
        try preview(.window(id), rect: info.frame, point: nil, lead: 0.15)
        let old = AX.frame(ax) ?? info.frame
        onMainSync { Stage.shared.protect(nil, window: dest) }
        var final = try animateFrame(ax, from: old, to: dest, key: "w\(id)")
        journal.append(JournalEntry(desc: "move window \(id)") { AX.setPosition(ax, old.origin); AX.setSize(ax, old.size); AX.setPosition(ax, old.origin) })
        let checkSize = p.bool("skydive") == true
        if checkSize {
            for _ in 0..<5 {
                if let frame = AX.frame(ax) {
                    final = frame
                    if Self.matches(frame, dest) { break }
                }
                try wait(0.05)
            }
        }
        let ok = abs(final.minX - dest.minX) < 8 && abs(final.minY - dest.minY) < 8
            && (!checkSize || (abs(final.width - dest.width) < 8 && abs(final.height - dest.height) < 8 && AX.frame(ax) != nil))
        onMain { Stage.shared.frame("act", target: .window(id), rect: final, style: .window, hue: Hue.tide, ttl: 1.6) }
        return ["ok": true, "verified": ok, "frame": final.jsonArray,
                "note": ok ? "" : "the app constrained the window size/position"]
    }

    private static func matches(_ rect: CGRect, _ goal: CGRect) -> Bool {
        zip(rect.jsonArray, goal.jsonArray).allSatisfy { abs($0 - $1) < 8 }
    }

    private func windowTile(_ p: [String: Any]) throws -> [String: Any] {
        guard let ids = (p["wins"] as? [Any])?.compactMap({ ($0 as? NSNumber)?.uint32Value }), !ids.isEmpty else {
            throw HandsError.bad("wins: [id, ...] required")
        }
        var layouts = (p["layouts"] as? [String]) ?? []
        if layouts.isEmpty {
            switch (p.str("layout") ?? "columns", ids.count) {
            case (_, 1): layouts = ["maximize"]
            case ("rows", 2): layouts = ["top", "bottom"]
            case ("grid", 3...4), (_, 4): layouts = ["top-left", "top-right", "bottom-left", "bottom-right"]
            case (_, 2): layouts = ["left", "right"]
            case (_, 3): layouts = ["left-third", "center-third", "right-third"]
            default: layouts = []
            }
        }
        var results: [[String: Any]] = []
        var items: [(CGWindowID, AXUIElement, CGRect, CGRect)] = []
        var tileScreen: NSScreen?
        for (i, id) in ids.enumerated() {
            var params: [String: Any] = ["win": Int(id)]
            params["expected_windows"] = p["expected_windows"]
            let (_, info, ax) = try window(params)
            let screen = tileScreen ?? Geo.screen(for: info.frame) ?? NSScreen.screens[0]
            if p.bool("skydive") == true && p["expected_windows"] != nil { tileScreen = screen }
            let visible = Geo.visibleFrame(of: screen)
            let dest: CGRect
            if i < layouts.count, let r = Hands.layoutRect(layouts[i], in: visible) { dest = r }
            else {
                let cols = Int(ceil(Double(ids.count).squareRoot())), rows = Int(ceil(Double(ids.count) / Double(cols)))
                let w = visible.width / CGFloat(cols), h = visible.height / CGFloat(rows)
                dest = CGRect(x: visible.minX + CGFloat(i % cols) * w, y: visible.minY + CGFloat(i / cols) * h, width: w, height: h).insetBy(dx: 6, dy: 6)
            }
            items.append((id, ax, AX.frame(ax) ?? info.frame, dest))
        }
        onMainSync {
            Stage.shared.protect(nil, window: items.reduce(CGRect.null) { $0.union($1.3) })
            for (id, _, _, dest) in items { Stage.shared.ghostFrame("w\(id)", rect: dest) }
        }
        try wait(0.35)
        for (id, ax, from, dest) in items {
            let final = try animateFrame(ax, from: from, to: dest, key: "w\(id)")
            journal.append(JournalEntry(desc: "tile window \(id)") { AX.setPosition(ax, from.origin); AX.setSize(ax, from.size) })
            results.append(["win": Int(id), "frame": final.jsonArray])
        }
        if let first = items.first, let info = Windows.info(first.0) { activate(info.pid, window: first.1) }
        if p.bool("skydive") == true {
            var applied: [String: String] = [:]
            for (i, item) in items.enumerated() {
                guard let current = AX.frame(item.1), Self.matches(current, item.3), applied[String(item.0)] == nil else {
                    return ["ok": true, "verified": false, "windows": results]
                }
                applied[String(item.0)] = i < layouts.count ? layouts[i] : "grid"
            }
            return ["ok": true, "verified": true, "layouts": applied, "windows": results]
        }
        return ["ok": true, "windows": results]
    }

    private func windowMin(_ p: [String: Any]) throws -> [String: Any] {
        let (id, info, ax) = try window(p)
        let on = p.bool("on") ?? true
        try preview(.window(id), rect: info.frame, point: nil, lead: 0.2)
        let was = AX.bool(ax, kAXMinimizedAttribute) ?? false
        AX.set(ax, kAXMinimizedAttribute, on ? kCFBooleanTrue : kCFBooleanFalse)
        journal.append(JournalEntry(desc: "minimize \(id)") { AX.set(ax, kAXMinimizedAttribute, was ? kCFBooleanTrue : kCFBooleanFalse) })
        onMain { Stage.shared.clear("act") }
        return ["ok": true]
    }

    private func windowClose(_ p: [String: Any]) throws -> [String: Any] {
        let (id, info, ax) = try window(p)
        try preview(.window(id), rect: info.frame, point: nil, lead: 0.4)
        guard let btn = AX.element(ax, kAXCloseButtonAttribute), AX.perform(btn, kAXPressAction) else {
            throw HandsError(code: "failed", message: "window has no close button")
        }
        onMain { Stage.shared.clear("act"); Stage.shared.shatter(rect: info.frame.insetBy(dx: info.frame.width * 0.3, dy: info.frame.height * 0.3)) }
        return ["ok": true]
    }

    private func windowFullscreen(_ p: [String: Any]) throws -> [String: Any] {
        let (id, info, ax) = try window(p)
        try preview(.window(id), rect: info.frame, point: nil, lead: 0.2)
        AX.set(ax, "AXFullScreen", (p.bool("on") ?? true) ? kCFBooleanTrue : kCFBooleanFalse)
        return ["ok": true]
    }

    // MARK: Generic screen capture

    private func screenshot(_ p: [String: Any]) throws -> [String: Any] {
        guard !Router.screenLocked else { throw HandsError(code: "locked", message: "screen is locked") }
        guard Capture.permitted else { throw HandsError(code: "no_permission", message: "Screen Recording permission not granted") }
        guard Prefs.eyes || (p.bool("include_self") ?? false) else {
            throw HandsError(code: "eyes_closed", message: "screen seeing is disabled in Genie settings")
        }
        let scope = (p.str("scope") ?? "screen").lowercased()
        guard ["element", "rect", "window", "screen"].contains(scope) else { throw HandsError.bad("scope must be element, rect, window, or screen") }
        let maxDim = CGFloat(max(256, min(8000, p.int("max_dim") ?? 2400)))
        let sem = DispatchSemaphore(value: 0)
        var shot: Capture.Shot?
        var failure: Error?
        Task.detached {
            do {
                switch scope {
                case "element":
                    guard let target = Target.parse(p["target"]), case .element(let handle) = target,
                          let element = AXRegistry.shared.get(handle), let rect = AX.frame(element),
                          rect.width >= 2, rect.height >= 2 else {
                        throw HandsError.bad("element screenshot needs a live AX element target")
                    }
                    shot = try await Capture.region(rect, maxDim: maxDim, quality: 0.9, includeSelf: false, showCursor: false)
                case "rect":
                    guard let rect = CGRect(json: p["rect"]), rect.width >= 2, rect.height >= 2 else {
                        throw HandsError.bad("rect must be [x,y,width,height]")
                    }
                    shot = try await Capture.region(rect, maxDim: maxDim, quality: 0.9, includeSelf: false, showCursor: false)
                case "window":
                    guard let value = p.int("win"), value > 0 else { throw HandsError.bad("window screenshot needs win") }
                    guard let id = CGWindowID(exactly: value) else { throw HandsError.bad("invalid window id") }
                    shot = try await Capture.window(id, maxDim: maxDim)
                default:
                    let screen: NSScreen?
                    if let index = p.int("screen"), index >= 0, index < NSScreen.screens.count {
                        screen = NSScreen.screens[index]
                    } else {
                        screen = Geo.screen(containing: Geo.mouse())
                    }
                    guard let screen else { throw HandsError.stale("screen") }
                    shot = try await Capture.region(Geo.toCG(screen.frame), maxDim: maxDim, quality: 0.9,
                                                    includeSelf: false, showCursor: false)
                }
            } catch { failure = error }
            sem.signal()
        }
        guard sem.wait(timeout: .now() + 20) == .success else { throw HandsError(code: "capture_timeout", message: "screenshot timed out") }
        if let e = failure {
            if let e = e as? HandsError { throw e }
            throw HandsError(code: "capture_failed", message: e.localizedDescription)
        }
        guard let shot else { throw HandsError(code: "capture_failed", message: "screenshot returned no image") }
        let copied = p.bool("copy") ?? false
        if copied {
            let wrote = onMainSync { () -> Bool in
                let pb = NSPasteboard.general
                pb.clearContents()
                guard let image = NSImage(data: shot.png), pb.writeObjects([image]) else { return false }
                // AppKit publishes TIFF for NSImage. Add the original PNG too so clients
                // that prefer PNG can consume it while ordinary paste targets keep working.
                pb.setData(shot.png, forType: NSPasteboard.PasteboardType("public.png"))
                let types = pb.types ?? []
                return types.contains(.tiff) || types.contains(NSPasteboard.PasteboardType("public.png"))
            }
            guard wrote else { throw HandsError(code: "clipboard_failed", message: "could not write screenshot image to clipboard") }
        }
        onMain { Stage.shared.frame("act-screenshot", target: .rect(shot.rect), rect: shot.rect, style: .region, hue: Hue.tide, ttl: 0.8) }
        return ["ok": true, "scope": scope, "rect": shot.rect.jsonArray,
                "pixels": [shot.pixelSize.width, shot.pixelSize.height], "copied": copied]
    }

    // MARK: Apps

    private func open(_ p: [String: Any]) throws -> [String: Any] {
        if let urlStr = p.str("url"), let url = URL(string: urlStr) {
            onMainSync { Stage.shared.glyph("open", text: "→", center: Stage.shared.presentationEmberCenter + CGPoint(x: 0, y: 42), cell: 3, hue: Hue.tide) }
            NSWorkspace.shared.open(url)
            Thread.sleep(forTimeInterval: 0.6)
            return ["ok": true, "observed": observe()]
        }
        if let path = p.str("path") {
            let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
            guard FileManager.default.fileExists(atPath: url.path) else { throw HandsError.bad("no such file: \(path)") }
            guard NSWorkspace.shared.open(url) else { throw HandsError(code: "failed", message: "系统没有打开 \(path)") }
            Thread.sleep(forTimeInterval: 0.6)
            return ["ok": true, "observed": observe()]
        }
        let exact = p.bool("skydive_exact") == true
        guard let name = p.str("app"), let appURL = AppFinder.url(for: name, exact: exact) else {
            throw exact ? HandsError(code: "app_not_found", message: "No exact application match") : HandsError.bad("app not found")
        }
        onMainSync { Stage.shared.glyph("open", text: "→", center: Stage.shared.presentationEmberCenter + CGPoint(x: 0, y: 42), cell: 3, hue: Hue.tide) }
        let sem = DispatchSemaphore(value: 0)
        var launched: NSRunningApplication?
        let cfg = NSWorkspace.OpenConfiguration(); cfg.activates = true
        NSWorkspace.shared.openApplication(at: appURL, configuration: cfg) { app, _ in launched = app; sem.signal() }
        _ = sem.wait(timeout: .now() + 6)
        guard let app = launched else { throw HandsError(code: "failed", message: "could not launch \(name)") }
        if exact {
            guard let expected = Bundle(url: appURL)?.bundleIdentifier, expected == app.bundleIdentifier
            else { throw HandsError(code: "not_verified", message: "Unexpected application identity") }
            app.activate(options: [])
            return ["ok": true, "pid": Int(app.processIdentifier), "bundle": expected]
        }
        // Wait for a window to appear, then frame it.
        var win: WinInfo?
        for _ in 0..<30 {
            try checkInterrupt()
            if let w = Windows.list(titles: false).first(where: { $0.pid == app.processIdentifier }) { win = Windows.info(w.id); break }
            Thread.sleep(forTimeInterval: 0.1)
        }
        app.activate(options: [])
        if let w = win {
            onMain { Stage.shared.frame("act", target: .window(w.id), rect: w.frame, style: .window, label: w.displayName, hue: Hue.tide, ttl: 1.8) }
            return ["ok": true, "app": app.localizedName ?? name, "window": w.json]
        }
        return ["ok": true, "app": app.localizedName ?? name, "note": "launched; no window yet"]
    }

    private func undo(_ p: [String: Any]) throws -> [String: Any] {
        let n = max(1, p.int("n") ?? 1)
        var done: [String] = []
        for _ in 0..<n {
            guard let e = journal.popLast() else { break }
            try e.undo(); done.append(e.desc)
        }
        if done.isEmpty {   // nothing reversible recorded: fall back to the app's own undo
            try pressCombo(Synth.parse("cmd+z")!)
            onMainSync { Stage.shared.keycap("cmd+z", near: Synth.cursor) }
            return ["ok": true, "via": "cmd+z"]
        }
        return ["ok": true, "undone": done]
    }
}

private extension FileManager {
    func directoryExists(atPath path: String) -> Bool {
        var isDirectory = ObjCBool(false)
        return fileExists(atPath: path, isDirectory: &isDirectory) && isDirectory.boolValue
    }
}
