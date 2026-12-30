import AppKit
import QuartzCore

/// The director: owns aura + dust, overlay windows, the frame clock, and the "show" vocabulary (06 §4).
final class Stage: NSObject {
    static let shared = Stage()
    // The pixels and their separate hit panels must follow the same Spaces, including other apps' full-screen sets.
    static let orbBehavior: NSWindow.CollectionBehavior = [.canJoinAllSpaces, .canJoinAllApplications,
                                                          .stationary, .fullScreenAuxiliary, .ignoresCycle]

    let aura = Aura()
    let dust = DustField(capacity: 1600)
    lazy var ember = Ember(dust: dust)
    private(set) var clock: Double = 0
    private var overlays: [OverlayWindow] = []
    private var link: CADisplayLink?
    private var lastTick: CFTimeInterval = 0
    private var marks: [String: Mark] = [:]
    private var trackTimer: Timer?
    private let trackQueue = DispatchQueue(label: "genie.stage.track")
    private var tracking = false
    private var operationPoint: CGPoint?
    private var operationTargetRect: CGRect?
    // Only a paired LivePilot operation owns a window watch. Identity invalidates
    // in-flight reads on replacement, disconnect, or completion.
    private final class Workspace {
        var front: CGWindowID?
        var frontFrame: CGRect?
        var frames: [CGRect] = []
        var action: OperationLayout.Action?
        var acting = false
        var destination: CGRect?
        var beside = false
        var manual = false
        var reading = false
        var nextRead: CFTimeInterval = 0

        func manualPlacement() {
            manual = true
            beside = false
            action = nil
            destination = nil
        }
    }
    private var workspace: Workspace?
    var enabled = true
    /// 0 = luminous pixels (dark backdrops), 1 = deep ink (light backdrops). Follows the system appearance for now.
    var ink: Float {
        NSApp.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? 0 : 1
    }

    struct Mark {
        enum Kind: String { case frame, outline, underline, point, scan }
        var key: String
        var target: Target
        var kind: Kind
        var style: FrameStyle
        var label: String?
        var number: Int?
        var hue: SIMD4<Float>
        var marching: Bool
        var lastRect: CGRect?
    }
    enum FrameStyle: String { case window, element, region }

    // MARK: Lifecycle

    func start() {
        rebuildOverlays()
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged),
                                               name: NSApplication.didChangeScreenParametersNotification, object: nil)
        for name in [NSWorkspace.activeSpaceDidChangeNotification, NSWorkspace.screensDidWakeNotification,
                     NSWorkspace.sessionDidBecomeActiveNotification] {
            NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(desktopChanged),
                                                               name: name, object: nil)
        }
        NotificationCenter.default.addObserver(self, selector: #selector(desktopChanged),
                                               name: NSApplication.didUnhideNotification, object: nil)
        trackTimer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.trackMarks()
            self.trackWorkspace()
            if self.ember.shown { OrbHandle.shared.checkApproach(Geo.mouse()) }
        }
        orbHomeOverride = Prefs.orbHome
        showEmber()
        wake()
    }

    @objc private func desktopChanged() {
        guard ember.shown, !NSApp.isHidden else { return }
        OrbHandle.shared.refreshAfterTransition()
        wake()
    }

    @objc private func screensChanged() {
        // screen(containing:) falls back to the nearest display even if this one disappeared.
        if let p = orbHomeOverride, !NSScreen.screens.contains(where: { Geo.toCG($0.frame).contains(p) }) {
            orbHomeOverride = nil
            Prefs.orbHome = nil
        }
        rebuildOverlays()
        guard ember.shown else { return }
        // A menu bar change can accompany a Space switch. Keep a parked orb where it is
        // unless its display disappeared. Only the actual home changes with the notch.
        if let p = operationPoint, !NSScreen.screens.contains(where: { Geo.toCG($0.frame).contains(p) }) {
            operationPoint = nil
            operationTargetRect = nil
        }
        if ember.presentationCenter != presentationEmberCenter {
            SenseFan.shared.hideNow()
            ember.move(to: presentationEmberCenter)
        }
        if workspace != nil { recheckOperationSpace() }
        Mist.shared.followOrb()
        desktopChanged()
    }

    /// Dropped the orb somewhere (OrbHandle drag): keep it on the display, then remember it on mouse-up.
    func moveEmber(to point: CGPoint) {
        guard let screen = Geo.screen(containing: point) ?? Geo.screen(containing: Geo.mouse()) else { return }
        let vis = Geo.visibleFrame(of: screen)
        let r: CGFloat = 18
        let c = CGPoint(x: min(max(point.x, vis.minX + r), vis.maxX - r),
                        y: min(max(point.y, vis.minY + r), vis.maxY - r))
        orbHomeOverride = c
        // A manual drag supersedes any temporary sidestep. A late layout
        // callback or task completion must not move the orb back under the user.
        operationPoint = nil
        operationTargetRect = nil
        workspace?.manualPlacement()
        ember.move(to: c)
        OrbHandle.shared.show(at: c)
        SenseFan.shared.hideNow()
        Mist.shared.followOrb()
        wake()
    }

    func commitEmberHome() {
        Prefs.orbHome = orbHomeOverride
        ember.activity()
    }

    /// Back to the notch (double-click the orb, or the menu).
    func resetEmberHome() {
        workspace?.manualPlacement()
        orbHomeOverride = nil
        Prefs.orbHome = nil
        showEmber()
        Mist.shared.followOrb()
    }

    private func rebuildOverlays() {
        overlays.forEach { $0.orderOut(nil) }
        overlays = NSScreen.screens.map { OverlayWindow(screen: $0) }
        overlays.forEach { $0.orderFrontRegardless() }
        link?.invalidate()
        if let screen = NSScreen.screens.first {
            let l = screen.displayLink(target: self, selector: #selector(tick(_:)))
            l.add(to: .main, forMode: .common)
            link = l
        }
        lastTick = CACurrentMediaTime()
    }

    /// Resume the frame clock (call after any visual change).
    func wake() {
        guard let l = link else { return }
        if l.isPaused { lastTick = CACurrentMediaTime(); l.isPaused = false }
        l.preferredFrameRateRange = CAFrameRateRange(minimum: 30, maximum: 120, preferred: 120)
    }

    @objc private func tick(_ l: CADisplayLink) {
        let now = CACurrentMediaTime()
        let dt = CGFloat(now - lastTick)
        lastTick = now
        clock += Double(dt)
        aura.step(dt: dt)
        if ember.shown { ember.update(now: now, dt: dt) }
        dust.step(dt: dt, now: now)
        overlays.forEach { $0.render(stage: self) }

        // Frame pacing: full rate while anything moves, a calm 30 fps while the orb plays an idle act on its own,
        // a trickle for the ambient drift, pause otherwise.
        let acting = ember.shown && ember.acting
        if dust.isBusy(ignoring: acting ? Ember.keys : []) || aura.isLively || (acting && ember.lively) {
            l.preferredFrameRateRange = CAFrameRateRange(minimum: 30, maximum: 120, preferred: 120)
        } else if acting {
            l.preferredFrameRateRange = CAFrameRateRange(minimum: 24, maximum: 30, preferred: 30)
        } else if aura.visible || dust.activeCount > 0 || ember.shown {
            // The orb's idle clock (sleepy at 90 s, asleep later) and its slow z's need frames even when nothing else
            // moves; without this the link pauses and the orb never falls asleep.
            l.preferredFrameRateRange = CAFrameRateRange(minimum: 8, maximum: 15, preferred: 12)
        } else {
            l.isPaused = true
        }
    }

    // MARK: Ember (home)

    /// Where the user dragged the orb (global CG); nil = the notch home. Persisted in Prefs.
    private var orbHomeOverride: CGPoint?

    var emberCenter: CGPoint {
        if let p = orbHomeOverride, NSScreen.screens.contains(where: { Geo.toCG($0.frame).contains(p) }) { return p }
        guard let s = NSScreen.screens.first else { return .zero }
        let info = DisplayInfo(screen: s)
        let cx = info.notch.z > 0 ? info.frame.minX + CGFloat(info.notch.x + info.notch.y) / 2 : info.frame.midX
        let y = info.frame.minY + (info.notch.z > 0 ? CGFloat(info.notch.z) + 17 : 20)
        return CGPoint(x: cx, y: y)
    }

    /// The orb's transient position while it gives a desktop target room.
    var presentationEmberCenter: CGPoint { operationPoint ?? emberCenter }
    var captionBesideOrb: Bool { workspace?.beside == true }

    func beginOperationSpace(livePilot: Bool = false) {
        if livePilot {
            workspace = Workspace()
            operationTargetRect = nil
            trackWorkspace()
        }
        guard operationPoint == nil, !OrbHandle.shared.dragging else { return }
        operationPoint = emberCenter
        ember.play(.nod)
        wake()
    }

    /// Geometry only. Keep WindowServer queries off the UI and input queues;
    /// waiting for a model reply or for a new document still needs tracking.
    private func trackWorkspace() {
        guard let space = workspace, !space.reading, !space.manual, ember.shown,
              !Mist.shared.interactive, !OrbHandle.shared.pressed,
              CACurrentMediaTime() >= space.nextRead else { return }
        space.reading = true
        space.nextRead = CACurrentMediaTime() + 0.25
        let pid = NSWorkspace.shared.frontmostApplication?.processIdentifier
        DispatchQueue.global(qos: .userInitiated).async {
            let wins = Windows.list(titles: false)
            let front = wins.first { $0.pid == pid } ?? wins.first
            let frames = wins.map(\.frame)
            DispatchQueue.main.async {
                guard self.workspace === space else { return }
                space.reading = false
                guard !space.manual, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { return }
                let changed = space.front != front?.id || space.frontFrame != front?.frame
                if space.front != nil, changed, !space.acting { space.action = nil }
                space.front = front?.id
                space.frames = frames
                space.frontFrame = front?.frame
                self.recheckOperationSpace()
            }
        }
    }

    /// Called synchronously before hit testing / sending events. Never wait for
    /// a fresh window list to clear a point, caret, or the path of a drag.
    func protect(_ action: OperationLayout.Action?, window: CGRect? = nil) {
        guard let space = workspace, !OrbHandle.shared.dragging, !Mist.shared.interactive else { return }
        space.acting = true
        space.action = action
        space.destination = window
        recheckOperationSpace()
    }

    func finishAction() {
        guard let space = workspace else { return }
        space.acting = false
        space.destination = nil
    }

    func makeRoom(for rect: CGRect, at point: CGPoint? = nil, window: Bool = false) {
        guard !OrbHandle.shared.dragging, !Mist.shared.interactive else { return }
        if workspace != nil {
            if window { protect(point.map { .init(rect, at: $0) }, window: rect) }
            else { protect(.init(rect, at: point)) }
            return
        }
        beginOperationSpace()
        operationTargetRect = rect
        let screen = Geo.screen(for: rect) ?? Geo.screen(containing: presentationEmberCenter)
        guard let screen else { return }
        let visible = Geo.visibleFrame(of: screen)
        let p = OperationLayout.position(current: presentationEmberCenter,
                                         visible: visible, size: Mist.shared.operationSize,
                                         target: rect, from: point)
        parkOrb(at: p)
    }

    private func parkOrb(at p: CGPoint) {
        guard p.distance(to: presentationEmberCenter) > (workspace == nil ? 2 : 0) else { return }
        operationPoint = p
        SenseFan.shared.hideNow()
        ember.move(to: p)
        OrbHandle.shared.show(at: p)
        Mist.shared.followOrb()
        wake()
    }

    func recheckOperationSpace() {
        if let space = workspace {
            let c = presentationEmberCenter
            guard ember.shown, !OrbHandle.shared.pressed, !Mist.shared.interactive,
                  let screen = Geo.screen(containing: c) else { return }
            let underPoint = space.acting ? space.action.flatMap { a in space.frames.first { $0.contains(a.point) } } : nil
            let window = space.manual ? nil : (space.destination ?? underPoint ?? space.frontFrame)
            let current = OperationLayout.Seat(center: c, beside: space.beside)
            let seat = OperationLayout.park(current: current, visible: Geo.visibleFrame(of: screen),
                                            size: Mist.shared.workspaceSize, window: window, action: space.action)
            space.beside = seat.beside
            if seat.center != c { parkOrb(at: seat.center) }
            else if seat.beside != current.beside { Mist.shared.followOrb() }
            return
        }
        guard let target = operationTargetRect else { return }
        makeRoom(for: target)
    }

    func endOperationSpace() {
        let beside = captionBesideOrb
        workspace = nil
        operationTargetRect = nil
        let displaced = operationPoint != nil && presentationEmberCenter != emberCenter
        operationPoint = nil
        if [.thinking, .working, .confirm].contains(aura.mode) {
            setMode(Mist.shared.inputMode ? .attentive : (aura.speaking ? .engaged : .ambient))
        }
        guard displaced || beside, !OrbHandle.shared.dragging, ember.shown else { return }
        SenseFan.shared.hideNow()
        ember.move(to: emberCenter)
        OrbHandle.shared.show(at: emberCenter)
        Mist.shared.followOrb()
        wake()
    }

    /// Home: the living pixel orb (see Ember).
    func showEmber() {
        operationPoint = nil
        operationTargetRect = nil
        ember.show(at: emberCenter)
        OrbHandle.shared.show(at: emberCenter)
        SenseFan.shared.hideNow()   // the fan belongs to where the orb was; it reopens on the next hover
        wake()
    }

    func setMode(_ m: Aura.Mode) {
        aura.mode = m
        ember.mode = m
        if m == .off { ember.hide(); OrbHandle.shared.hide(); SenseFan.shared.hideNow() } else if !ember.shown { showEmber() }
        if m == .thinking { thinking(true) } else { thinking(false) }
        wake()
    }

    /// The user reached for Genie (typed, clicked, pointed, card button): reset the idle clock and wake the orb.
    func userActivity() { ember.activity() }

    private func thinking(_ on: Bool) {
        if on {
            dust.set("think", points: Shapes.ring(presentationEmberCenter, radius: 23, count: 12), hue: Hue.orchid, size: 2.4, release: .fade) { [unowned self] f, age in
                f.points = Shapes.ring(self.presentationEmberCenter, radius: 23, count: 12, phase: CGFloat(age) * 2.6)
                for i in f.bright.indices { f.bright[i] = CGFloat(i) / 12 * 0.6 }
            }
        } else { dust.release("think") }
    }

    // MARK: Marks (tracked highlights)

    func frame(_ key: String, target: Target, rect: CGRect, style: FrameStyle = .window, label: String? = nil,
               number: Int? = nil, hue: SIMD4<Float> = Hue.ion, marching: Bool = false, ttl: Double? = nil) {
        let m = Mark(key: key, target: target, kind: .frame, style: style, label: label, number: number,
                     hue: hue, marching: marching, lastRect: nil)
        place(m, rect: rect)
        scheduleExpiry(key, ttl)
        ember.look(at: CGPoint(x: rect.midX, y: rect.midY), for: 1.6)
    }

    func outline(_ key: String, target: Target, rect: CGRect, hue: SIMD4<Float> = Hue.ion, ttl: Double? = nil) {
        place(Mark(key: key, target: target, kind: .outline, style: .region, label: nil, number: nil, hue: hue, marching: true), rect: rect)
        scheduleExpiry(key, ttl)
    }

    func underline(_ key: String, target: Target, rect: CGRect, hue: SIMD4<Float> = Hue.ion, ttl: Double? = nil) {
        place(Mark(key: key, target: target, kind: .underline, style: .region, label: nil, number: nil, hue: hue, marching: false), rect: rect)
        scheduleExpiry(key, ttl)
    }

    func point(_ key: String, target: Target, rect: CGRect, hue: SIMD4<Float> = Hue.ion, ttl: Double? = nil) {
        place(Mark(key: key, target: target, kind: .point, style: .region, label: nil, number: nil, hue: hue, marching: false), rect: rect)
        scheduleExpiry(key, ttl)
    }

    /// "Reading this": a sheet of soft light sweeps over the region once (Sheen), not a line of pixels.
    func scan(_ key: String, target: Target, rect: CGRect, hue: SIMD4<Float> = Hue.tide, ttl: Double? = 2.4) {
        dust.release("m:\(key)")
        marks[key] = nil
        let tint = NSColor(srgbRed: CGFloat(hue.x), green: CGFloat(hue.y), blue: CGFloat(hue.z), alpha: 1)
        Sheen.shared.sweep(key, rect: rect, tint: tint, ttl: ttl ?? 1.4)
        wake()
    }

    func clear(_ key: String? = nil) {
        Sheen.shared.clear(key)
        if let key {
            marks[key] = nil
            for suffix in ["", "#n", "#o"] { dust.release("m:\(key)\(suffix)") }
            Tags.shared.hide(key)
        } else {
            for k in marks.keys { Tags.shared.hide(k) }
            marks.removeAll()
            dust.releaseAll(except: Ember.keys.union(["think"]))
        }
        wake()
    }

    func markRect(_ key: String) -> CGRect? { marks[key]?.lastRect }
    var markKeys: [String] { Array(marks.keys) }

    private var expiryTokens: [String: UUID] = [:]
    private func scheduleExpiry(_ key: String, _ ttl: Double?) {
        let token = UUID()
        expiryTokens[key] = token
        guard let ttl else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + ttl) { [weak self] in
            guard let self, self.expiryTokens[key] == token else { return }
            self.clear(key)
        }
    }

    private func place(_ m: Mark, rect: CGRect) {
        var m = m
        m.lastRect = rect
        marks[m.key] = m
        build(m, rect: rect)
        wake()
    }

    private func build(_ m: Mark, rect: CGRect) {
        let k = "m:\(m.key)"
        switch m.kind {
        case .frame:
            let element = m.style == .element
            let arm: CGFloat = element ? 10 : 24
            let off: CGFloat = element ? 3 : 6
            dust.set(k, points: Shapes.reticle(rect, arm: arm, offset: off, spacing: element ? 4 : 6),
                     hue: m.hue, size: element ? 3.4 : 4.8)
            var labelX = rect.minX - off
            let top = rect.minY - off
            let screenTop = Geo.screen(containing: rect.center).map { Geo.toCG($0.frame).minY } ?? 0
            let above = top - screenTop > 34
            if let n = m.number {
                let cell: CGFloat = 3
                let size = PixelFont.bitmap(for: String(n)).size(cell: cell)
                let origin = above ? CGPoint(x: rect.minX - off + 2, y: top - size.height - 12)
                                   : CGPoint(x: rect.minX - off + 14, y: top + 12)
                dust.set(k + "#n", points: Shapes.text(String(n), at: origin, cell: cell), hue: m.hue, size: 2.8)
                labelX = origin.x + size.width + 8
            } else { dust.release(k + "#n") }
            if m.marching {
                let r = rect.insetBy(dx: -off, dy: -off)
                let spacing: CGFloat = max(14, 2 * (r.width + r.height) / 220)
                let base = Shapes.outline(r, spacing: spacing)
                dust.set(k + "#o", points: base, hue: m.hue, size: 2.4) { f, age in
                    let n = CGFloat(max(f.bright.count, 1))
                    for i in f.bright.indices {
                        let ph = (CGFloat(i) / n - CGFloat(age) * 0.18).truncatingRemainder(dividingBy: 1)
                        let w = ph < 0 ? ph + 1 : ph
                        f.bright[i] = pow(max(0, sin(w * .pi * 2)), 8) * 0.9
                    }
                }
            } else { dust.release(k + "#o") }
            if let label = m.label, !label.isEmpty {
                Tags.shared.show(m.key, text: label, at: CGPoint(x: labelX, y: above ? top - 30 : top + 8),
                                 tint: m.hue)
            } else { Tags.shared.hide(m.key) }

        case .outline:
            let spacing = max(8, 2 * (rect.width + rect.height) / 260)
            dust.set(k, points: Shapes.outline(rect.insetBy(dx: -4, dy: -4), spacing: spacing), hue: m.hue, size: 3) { f, age in
                let n = CGFloat(max(f.bright.count, 1))
                for i in f.bright.indices {
                    var w = (CGFloat(i) / n - CGFloat(age) * 0.22).truncatingRemainder(dividingBy: 1)
                    if w < 0 { w += 1 }
                    f.bright[i] = pow(max(0, sin(w * .pi * 2)), 6)
                }
            }

        case .underline:
            dust.set(k, points: Shapes.underline(rect, spacing: 5), hue: m.hue, size: 3)

        case .point:
            let cell: CGFloat = 4
            let screen = Geo.screen(containing: rect.center).map { Geo.toCG($0.frame) } ?? rect
            let below = rect.minY - screen.minY < 70
            let bmp = below ? PixelArt.chevronDown.rotated90().rotated90() : PixelArt.chevronDown
            let sz = bmp.size(cell: cell)
            let baseY = below ? rect.maxY + 10 : rect.minY - 10 - sz.height
            let origin = CGPoint(x: rect.midX - sz.width / 2, y: baseY)
            let base = bmp.points(origin: origin, cell: cell)
            let dir: CGFloat = below ? -1 : 1
            dust.set(k, points: base, hue: m.hue, size: 3.4) { f, age in
                let dy = CGFloat(sin(age * 2 * .pi / 1.1)) * 3 * dir
                f.points = base.map { CGPoint(x: $0.x, y: $0.y + dy) }
            }

        case .scan:
            let n = max(6, min(Int(rect.width / 6), 180))
            dust.set(k, points: Shapes.hline(y: rect.minY, from: rect.minX, to: rect.maxX, spacing: rect.width / CGFloat(n)),
                     hue: m.hue, size: 3) { f, age in
                let u = CGFloat((age / 1.2).truncatingRemainder(dividingBy: 1))
                let y = rect.minY + Ease.inOut(u) * rect.height
                f.points = Shapes.hline(y: y, from: rect.minX, to: rect.maxX, spacing: rect.width / CGFloat(n))
                for i in f.bright.indices { f.bright[i] = 0.3 + 0.3 * sin(CGFloat(i) * 0.4 + CGFloat(age) * 6) }
            }
        }
    }

    /// Re-resolve dynamic targets (windows / elements move) and rebuild their formations.
    private func trackMarks() {
        guard !tracking else { return }
        let dynamic = marks.values.filter { $0.target.isDynamic && $0.kind != .scan }
        guard !dynamic.isEmpty else { return }
        tracking = true
        trackQueue.async {
            var updates: [(String, CGRect?)] = []
            for m in dynamic { updates.append((m.key, m.target.resolve())) }
            DispatchQueue.main.async {
                self.tracking = false
                for (key, rect) in updates {
                    guard var m = self.marks[key] else { continue }
                    guard let rect else { continue }
                    if let last = m.lastRect, abs(last.minX - rect.minX) < 1, abs(last.minY - rect.minY) < 1,
                       abs(last.width - rect.width) < 1, abs(last.height - rect.height) < 1 { continue }
                    m.lastRect = rect
                    self.marks[key] = m
                    self.build(m, rect: rect)
                    self.wake()
                }
            }
        }
    }

    // MARK: One-shot glyphs

    func glyph(_ key: String, text: String, center: CGPoint, cell: CGFloat = 4, hue: SIMD4<Float> = Hue.ion, ttl: Double? = 1.6) {
        let b = PixelFont.bitmap(for: text)
        let sz = b.size(cell: cell)
        let origin = CGPoint(x: center.x - sz.width / 2, y: center.y - sz.height / 2)
        dust.set("g:\(key)", points: b.points(origin: origin, cell: cell), hue: hue, size: cell * 0.9, ttl: ttl)
        wake()
    }

    /// Pixel keycaps for a combo like "cmd+shift+t" (06 §6).
    func keycap(_ combo: String, near p: CGPoint, ttl: Double = 1.1) {
        let cell: CGFloat = 3
        var x = p.x + 18, glyphs: [CGPoint] = [], boxes: [CGPoint] = []
        let y = p.y + 22
        for token in Keycaps.symbols(for: combo) {
            let b = PixelFont.bitmap(for: token)
            let sz = b.size(cell: cell)
            let box = CGRect(x: x, y: y, width: max(sz.width + 16, 34), height: sz.height + 16)
            glyphs += b.points(origin: CGPoint(x: Geo.snap(box.midX - sz.width / 2, 1), y: Geo.snap(box.midY - sz.height / 2, 1)), cell: cell)
            boxes += Shapes.outline(box, spacing: 6)
            x = box.maxX + 6
        }
        dust.set("g:keycap", points: glyphs, hue: Hue.ember, size: 2.8, ttl: ttl)
        dust.set("g:keycap#b", points: boxes, hue: Hue.ember, size: 1.8, ttl: ttl)
        wake()
    }

    /// Ghost pointer with its hot spot at `p`.
    func hand(at p: CGPoint, hue: SIMD4<Float> = Hue.ion) {
        let cell: CGFloat = 3
        dust.set("hand", points: PixelArt.cursor.points(origin: CGPoint(x: p.x - 1.5, y: p.y - 1.5), cell: cell),
                 hue: hue, size: 2.6)
        ember.look(at: p, for: 2.5)   // Genie watches its own hand
        wake()
    }
    func hideHand() { dust.release("hand"); wake() }

    func ripple(at p: CGPoint, hue: SIMD4<Float> = Hue.tide) {
        let key = "g:ripple:\(UUID().uuidString.prefix(6))"
        dust.set(key, points: Shapes.ring(p, radius: 4, count: 14), hue: hue, size: 2.6, ttl: 0.42,
                 spawnInPlace: true, release: .fade) { f, age in
            let r = 4 + 26 * Ease.emerge(CGFloat(age / 0.42))
            f.points = Shapes.ring(p, radius: r, count: 14)
        }
        wake()
    }

    /// Dotted target outline for a window move/resize preview (06 §7).
    func ghostFrame(_ key: String, rect: CGRect, ttl: Double? = nil) {
        let spacing = max(10, 2 * (rect.width + rect.height) / 240)
        dust.set("gf:\(key)", points: Shapes.outline(rect, spacing: spacing), hue: Hue.tide, size: 2.6, ttl: ttl)
        wake()
    }
    func clearGhostFrames() { dust.releaseAll(prefix: "gf:"); wake() }

    func pausedGlyph(near p: CGPoint) {
        glyph("paused", text: "‖", center: CGPoint(x: p.x + 22, y: p.y + 22), cell: 3, hue: Hue.ember, ttl: 2.5)
    }

    /// Card crystallization: dust flies in and forms a mosaic of the card's silhouette.
    func mosaic(_ key: String, rect: CGRect, hold: Double = 0.5) {
        dust.set("mo:\(key)", points: Shapes.grid(rect, maxCount: 260), hue: Hue.ion, size: 3.2, release: .fade)
        DispatchQueue.main.asyncAfter(deadline: .now() + hold) { [weak self] in self?.dust.release("mo:\(key)") }
        wake()
    }

    /// Card dissolve: the glass breaks into pixels that stream back to the nearest edge.
    func shatter(rect: CGRect) {
        let key = "sh:\(UUID().uuidString.prefix(6))"
        dust.set(key, points: Shapes.grid(rect, maxCount: 200), hue: Hue.ion, size: 3, spawnInPlace: true)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { [weak self] in self?.dust.release(key) }
        wake()
    }

    func flinch() {
        // "收手": everything except home collapses back to the aura.
        Tags.shared.hideAll()
        marks.removeAll()
        dust.releaseAll(except: Ember.keys)
        ember.play(.oops)
        glyph("stop", text: "✕", center: emberCenter + CGPoint(x: 0, y: 40), cell: 3, hue: Hue.ember, ttl: 0.9)
        wake()
    }
}

enum Keycaps {
    static func symbols(for combo: String) -> [String] {
        combo.lowercased().split(separator: "+").map { t -> String in
            switch t.trimmingCharacters(in: .whitespaces) {
            case "cmd", "command", "⌘": return "⌘"
            case "shift", "⇧": return "⇧"
            case "alt", "opt", "option", "⌥": return "⌥"
            case "ctrl", "control", "⌃": return "⌃"
            case "return", "enter": return "↩"
            case "tab": return "⇥"
            case "esc", "escape": return "ESC"
            case "space": return "SPACE"
            case "delete", "backspace": return "⌫"
            case "left": return "←"
            case "right": return "→"
            case "up": return "↑"
            case "down": return "↓"
            default: return String(t).uppercased()
            }
        }
    }
}
