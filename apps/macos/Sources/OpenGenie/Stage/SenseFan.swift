import AppKit
import simd

/// The four senses as a small fan under the orb (docs/02 §5.7). It isn't a row of buttons: each sense is a little
/// pixel glyph made of the same dust as Genie — an ear, parted lips, an eye, a pointer — that flows out of its
/// body while the pointer rests on it and folds back in when it leaves. On: lit in the sense's colour; off: dim, with
/// a one-pixel slash. Transparent hit panels sit over each glyph to take the click.
final class SenseFan {
    static let shared = SenseFan()

    private struct Sense {
        let id: String
        let tip: String
        let hue: SIMD4<Float>
        let glyph: [String]   // square pixel grid, X = lit
        var cell: CGFloat { glyph.count == 7 ? 2.2 : 1.45 }

        // Reduce the glow on finer grids so neighbouring strokes stay distinct.
        func brightness(on: Bool, hovered: Bool) -> CGFloat {
            let boost: CGFloat = on ? (hovered ? 0.55 : 0.25) : -0.25
            return glyph.count == 7 ? boost : boost - 0.63
        }
    }
    private let senses: [Sense] = [
        // 听: ear with a curved inner fold and lobe
        .init(id: "hear", tip: "听", hue: Hue.ion, glyph: [
            "....XXXXX....",
            "..XXX...XX...",
            "..X......XX..",
            ".XX..XXX..XX.",
            ".X..XX..X..X.",
            ".X..X......X.",
            "....XX....XX.",
            ".....XX..XX..",
            "....XX..XX...",
            ".......XX....",
            "..X....X.....",
            "..XX..XX.....",
            "...XXXX......",
        ]),
        // 说: parted lips
        .init(id: "speak", tip: "说", hue: Hue.ion, glyph: [
            ".............",
            ".............",
            "...XXX.XXX...",
            "..XX..X..XX..",
            ".XX.......XX.",
            ".X..XXXXX..X.",
            "XXXX.....XXXX",
            ".XX.......XX.",
            "..XX.....XX..",
            "...XXXXXXX...",
            ".............",
            ".............",
            ".............",
        ]),
        // 看: almond-shaped lids, iris and glint
        .init(id: "see", tip: "看", hue: Hue.ion, glyph: [
            ".............",
            ".............",
            "....XXXXX....",
            "..XX.....XX..",
            ".XX..XXX..XX.",
            "XX..X..XX..XX",
            "X...X.XXX...X",
            ".X..XXXXX..X.",
            "..X..XXX..X..",
            "...XX...XX...",
            ".....XXX.....",
            ".............",
            ".............",
        ]),
        // 做: Genie's own ghost pointer
        .init(id: "act", tip: "做", hue: Hue.ion, glyph: [
            "X......",
            "XX.....",
            "XXX....",
            "XXXX...",
            "XXXXX..",
            "XX.X...",
            "...XX..",
        ]),
    ]
    /// Left to right under the orb (the notch owns the top); angles in CG space, y grows downward.
    private let angles: [CGFloat] = [148, 110, 70, 32]
    private static let radius: CGFloat = 37
    private static let hit: CGFloat = 26

    private var panels: [NSPanel] = []
    private(set) var visible = false
    private var awayTimer: Timer?
    private var watch: Timer?
    private var hoveredIndex: Int?
    private var openedAt: CFTimeInterval = 0
    private var flashAt: [Int: CFTimeInterval] = [:]
    private var onState: [Bool] = [true, true, true, true]

    private static func key(_ i: Int) -> String { "fan.\(i)" }

    // MARK: Show / hide

    func show() {
        guard Stage.shared.ember.shown else { return }
        if panels.isEmpty { build() }
        awayTimer?.invalidate(); awayTimer = nil
        let reopening = visible
        visible = true
        if !reopening { openedAt = CACurrentMediaTime() }
        readState()
        let c = Stage.shared.presentationEmberCenter
        for i in senses.indices {
            let p = panels[i]
            p.ignoresMouseEvents = false
            p.setFrame(Geo.toAppKit(hitRect(i, around: c)), display: true)
            p.orderFrontRegardless()
            if !reopening || !Stage.shared.dust.has(Self.key(i)) { draw(i) }
        }
        Stage.shared.wake()
        startWatching()
    }

    /// The pointer left the orb: fold, unless it went straight onto a glyph.
    func hoverEnded() {
        guard visible else { return }
        awayTimer?.invalidate()
        awayTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: false) { [weak self] _ in
            guard let self, self.visible, !self.pointerInside() else { return }
            self.fold()
        }
    }

    /// The orb went away (screen change, mode off): no fan without it.
    func hideNow() {
        guard visible else { return }
        visible = false
        awayTimer?.invalidate(); awayTimer = nil
        watch?.invalidate(); watch = nil
        for (i, p) in panels.enumerated() { p.orderOut(nil); Stage.shared.dust.release(Self.key(i)) }
    }

    private func fold() {
        guard visible else { return }
        visible = false
        hoveredIndex = nil
        watch?.invalidate(); watch = nil
        for p in panels { p.orderOut(nil) }
        // The glyphs pour back into the orb's body, then fade there.
        let c = Stage.shared.presentationEmberCenter
        for i in senses.indices {
            let k = Self.key(i)
            guard let f = Stage.shared.dust.formations[k] else { continue }
            let from = f.points
            // Each pixel fades from its own alpha: the slash cells of a sense that is on sit at 0 and must stay hidden.
            let fromAlpha = f.alphas ?? Array(repeating: 1, count: from.count)
            let foldStart = CACurrentMediaTime()
            f.animate = { f, _ in
                let t = min(1, CGFloat(CACurrentMediaTime() - foldStart) / 0.26)
                let e = t * t
                let k = max(0, 1 - e * 1.15)
                f.points = from.map { p in CGPoint(x: p.x + (c.x - p.x) * e, y: p.y + (c.y - p.y) * e) }
                f.alphas = from.indices.map { i in (i < fromAlpha.count ? fromAlpha[i] : 0) * k }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in
                guard let self, !self.visible else { return }
                Stage.shared.dust.release(k)
            }
        }
        Stage.shared.wake()
    }

    private func startWatching() {
        watch?.invalidate()
        watch = Timer.scheduledTimer(withTimeInterval: 0.08, repeats: true) { [weak self] _ in
            guard let self, self.visible else { return }
            if !self.pointerInside() { self.fold(); return }
            let h = self.glyphUnderPointer()
            if h != self.hoveredIndex { self.hoveredIndex = h; Stage.shared.wake() }
        }
    }

    /// On the orb, on a glyph, or in the band between them (so crossing a gap doesn't close the fan).
    private func pointerInside() -> Bool {
        let m = Geo.mouse(), c = Stage.shared.presentationEmberCenter
        let d = hypot(m.x - c.x, m.y - c.y)
        if d <= 26 { return true }
        // the lower half-ring the glyphs sit on
        if m.y >= c.y - 6 && abs(d - Self.radius) <= 22 { return true }
        return glyphUnderPointer() != nil
    }

    private func glyphUnderPointer() -> Int? {
        let m = Geo.mouse(), c = Stage.shared.presentationEmberCenter
        for i in senses.indices where hitRect(i, around: c).insetBy(dx: -3, dy: -3).contains(m) { return i }
        return nil
    }

    // MARK: State

    func refresh() {
        guard visible else { readState(); return }
        let before = onState
        readState()
        for i in senses.indices where before[i] != onState[i] { flashAt[i] = CACurrentMediaTime() }
        Stage.shared.wake()
    }

    private func readState() {
        guard let app = NSApp.delegate as? AppDelegate else { return }
        onState = senses.map { app.senseOn($0.id) }
    }

    // MARK: Drawing (dust)

    private func centre(_ i: Int, around c: CGPoint) -> CGPoint {
        let a = angles[i] * .pi / 180
        return CGPoint(x: c.x + cos(a) * Self.radius, y: c.y + sin(a) * Self.radius)
    }

    private func hitRect(_ i: Int, around c: CGPoint) -> CGRect {
        let p = centre(i, around: c), s = Self.hit
        return CGRect(x: p.x - s / 2, y: p.y - s / 2, width: s, height: s)
    }

    /// The glyph's lit cells (centred), plus the slash cells used when the sense is off.
    private func cells(_ i: Int) -> (glyph: [CGPoint], slash: [CGPoint]) {
        let rows = senses[i].glyph
        let mid = rows.count / 2
        var g: [CGPoint] = []
        for (r, row) in rows.enumerated() {
            for (col, ch) in row.enumerated() where ch == "X" { g.append(CGPoint(x: CGFloat(col - mid), y: CGFloat(r - mid))) }
        }
        // Scale the off-state slash with the glyph.
        let slash = (-mid...mid).map { k in CGPoint(x: CGFloat(-k), y: CGFloat(k)) }
        return (g, slash)
    }

    private func draw(_ i: Int) {
        let s = senses[i]
        let (glyph, slash) = cells(i)
        let n = glyph.count + slash.count
        let k = Self.key(i)
        let start = CACurrentMediaTime()
        let delay = Double(i) * 0.045
        let origin = Stage.shared.presentationEmberCenter
        let initial = Array(repeating: origin, count: n)
        Stage.shared.dust.set(k, points: initial, hue: s.hue, size: s.cell * 0.86, spawnInPlace: true, release: .fade,
                              bright: Array(repeating: 0, count: n)) { [weak self] f, _ in
            guard let self else { return }
            let now = CACurrentMediaTime()
            let c = Stage.shared.presentationEmberCenter
            let target = self.centre(i, around: c)
            // grow out of the orb along a gentle curve, a little after the one before
            let t = min(1, max(0, CGFloat(now - start - delay) / 0.34))
            let e = 1 - pow(1 - t, 3)
            let on = self.onState[i]
            let hovered = self.hoveredIndex == i
            let flash = max(0, 1 - CGFloat(now - (self.flashAt[i] ?? -10)) / 0.45)
            let scale = min(s.cell * (hovered ? 1.18 : 1) * (1 + 0.25 * flash), Self.hit / CGFloat(s.glyph.count))
            let bob = (hovered ? 0.9 : 0.45) * sin(CGFloat(now) * 2.6 + CGFloat(i) * 1.3)
            var pts: [CGPoint] = [], br: [CGFloat] = [], al: [CGFloat] = []
            pts.reserveCapacity(n); br.reserveCapacity(n); al.reserveCapacity(n)
            for (j, g) in glyph.enumerated() {
                let dst = CGPoint(x: target.x + g.x * scale, y: target.y + g.y * scale + bob)
                let lag = CGFloat(j % 5) * 0.04
                let ej = max(0, min(1, (e - lag) / max(0.01, 1 - lag)))
                let mid = CGPoint(x: (origin.x + dst.x) / 2 + (dst.x - c.x) * 0.15, y: max(origin.y, dst.y) + 6)
                let u = 1 - ej
                pts.append(CGPoint(x: u * u * c.x + 2 * u * ej * mid.x + ej * ej * dst.x,
                                   y: u * u * c.y + 2 * u * ej * mid.y + ej * ej * dst.y))
                br.append(s.brightness(on: on, hovered: hovered) + 0.6 * flash)
                al.append(ej * (on ? 1 : (hovered ? 0.75 : 0.55)))
            }
            for sl in slash {
                pts.append(CGPoint(x: target.x + sl.x * scale, y: target.y + sl.y * scale + bob))
                br.append(0.1 + 0.4 * flash)
                al.append(on ? 0 : e * (hovered ? 0.95 : 0.75))
            }
            f.points = pts; f.bright = br; f.alphas = al
            f.hue = on ? s.hue : simd_mix(s.hue, SIMD4<Float>(0.55, 0.57, 0.66, 0), SIMD4(repeating: 0.7))
            f.slow = !(hovered || flash > 0 || t < 1)
        }
        Stage.shared.dust.formations[k]?.alphaRate = 16
    }

    /// Settled fan for the offscreen render test (`--render-orb`): same glyphs and layout, no animation.
    static func preview(into dust: DustField, around c: CGPoint, on: [Bool], hovered: Int? = nil) {
        let fan = SenseFan()
        for (i, s) in fan.senses.enumerated() {
            let (glyph, slash) = fan.cells(i)
            let isOn = i < on.count ? on[i] : true
            let hov = hovered == i
            let target = fan.centre(i, around: c)
            let scale = s.cell * (hov ? 1.18 : 1)
            var pts: [CGPoint] = [], br: [CGFloat] = [], al: [CGFloat] = []
            for g in glyph {
                pts.append(CGPoint(x: target.x + g.x * scale, y: target.y + g.y * scale))
                br.append(s.brightness(on: isOn, hovered: hov))
                al.append(isOn ? 1 : (hov ? 0.75 : 0.55))
            }
            if !isOn {
                for sl in slash {
                    pts.append(CGPoint(x: target.x + sl.x * scale, y: target.y + sl.y * scale))
                    br.append(0.1); al.append(hov ? 0.95 : 0.75)
                }
            }
            let hue = isOn ? s.hue : simd_mix(s.hue, SIMD4<Float>(0.55, 0.57, 0.66, 0), SIMD4(repeating: 0.7))
            let f = dust.set(key(i), points: pts, hue: hue, size: s.cell * 0.86, spawnInPlace: true, bright: br)
            f.alphas = al
            f.animate = { f, _ in f.alphas = al }
        }
    }

    // MARK: Hit panels

    private func build() {
        for (i, s) in senses.enumerated() {
            let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: Self.hit, height: Self.hit),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
            p.isOpaque = false
            p.backgroundColor = .clear
            p.hasShadow = false
            p.animationBehavior = .none
            p.level = NSWindow.Level(rawValue: NSWindow.Level.popUpMenu.rawValue + 2)
            p.collectionBehavior = Stage.orbBehavior
            p.hidesOnDeactivate = false
            p.isReleasedWhenClosed = false
            p.becomesKeyOnlyIfNeeded = true
            let v = FanHit(frame: NSRect(x: 0, y: 0, width: Self.hit, height: Self.hit))
            v.toolTip = s.tip
            v.onClick = { [weak self] in self?.flip(i) }
            p.contentView = v
            panels.append(p)
        }
    }

    private func flip(_ i: Int) {
        guard let app = NSApp.delegate as? AppDelegate else { return }
        let s = senses[i]
        app.setSense(s.id, !app.senseOn(s.id))
        refresh()
        Stage.shared.ember.play(onState[i] ? .nod : .oops)
        Stage.shared.userActivity()
    }
}

/// A transparent disc over a glyph that takes the click (the window server skips fully clear pixels).
private final class FanHit: NSView {
    var onClick: (() -> Void)?
    override var isOpaque: Bool { false }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
    override func draw(_ dirtyRect: NSRect) {
        NSColor.black.withAlphaComponent(0.01).setFill()
        NSBezierPath(ovalIn: bounds).fill()
    }
    override func mouseDown(with e: NSEvent) { onClick?() }
}
