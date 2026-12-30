import AppKit
import simd

/// Genie spectrum (02 §3.1). `w` is used as a brightness boost slot by the renderer.
/// The four roles follow the colour theme (Theme.swift): ion = the body, tide = listening / working,
/// orchid = thinking, ember = speaking / confirming. Danger stays red in every theme.
enum Hue {
    static var ion = SIMD4<Float>(0.486, 0.549, 1.0, 0)      // #7C8CFF
    static var tide = SIMD4<Float>(0.369, 0.902, 0.784, 0)   // #5EE6C8
    static var orchid = SIMD4<Float>(0.769, 0.545, 1.0, 0)   // #C48BFF
    static var ember = SIMD4<Float>(1.0, 0.706, 0.541, 0)    // #FFB48A
    static let danger = SIMD4<Float>(1.0, 0.43, 0.43, 0)
    static func named(_ s: String?) -> SIMD4<Float> {
        switch s {
        case "tide", "ok": return tide
        case "orchid", "think": return orchid
        case "ember", "warn", "confirm": return ember
        case "danger": return danger
        default: return ion
        }
    }
}

struct DustInstance {
    var pos: SIMD2<Float>
    var dir: SIMD2<Float>
    var size: Float
    var stretch: Float
    var alpha: Float
    var glow: Float
    var color: SIMD4<Float>
}

struct Particle {
    /// ghost: let go and faded out, but kept for a moment where it was — the next effect nearby is drawn with it.
    enum Phase { case hidden, waiting, flying, settled, ghost }
    var phase: Phase = .hidden
    var pos = CGPoint.zero
    var prev = CGPoint.zero
    var start = CGPoint.zero
    var ctrl = CGPoint.zero
    var target = CGPoint.zero
    var t: CGFloat = 0
    var dur: CGFloat = 0.5
    var delay: CGFloat = 0
    var alpha: CGFloat = 0
    var startAlpha: CGFloat = 1
    var targetAlpha: CGFloat = 1
    var flash: CGFloat = 0
    var alphaRate: CGFloat = 9
    var size: CGFloat = 4
    var hue = Hue.ion
    var bright: CGFloat = 0
    var owner: Int = -1
    var vel = CGPoint.zero
    var settleRate: CGFloat = 22      // how quickly a settled pixel closes on its target (lower = a softer glide)
    var pop: CGFloat = 0.6            // brightness flash when it appears in place
    var releasedAt: CFTimeInterval = 0
}

final class Formation {
    /// How pixels leave when the formation goes: `dissolve` (default) fades out where it stands with a slight drift;
    /// `fade` fades out exactly in place (UI that sits still, like the orb). Either way they never fly off to the screen
    /// edge: what is let go of lingers briefly, and the next effect nearby is made from it (a hand-off).
    enum Release { case dissolve, fade }
    let id: Int
    let key: String
    var points: [CGPoint] = []
    var bright: [CGFloat] = []
    var size: CGFloat = 4
    var hue = Hue.ion
    var particles: [Int] = []
    let born: CFTimeInterval
    var ttl: CFTimeInterval?
    var release: Release = .dissolve
    var spawnInPlace = false
    var side: CGFloat = Bool.random() ? 1 : -1
    /// Slow ambient animation (e.g. breathing) — doesn't require the full frame rate.
    var slow = false
    /// Optional per-pixel opacity (animated formations), and how fast pixels ease toward it.
    var alphas: [CGFloat]?
    var alphaRate: CGFloat = 9
    /// Per-frame animation: may rewrite `points` / `bright` / `alphas` / `hue`. Argument is age in seconds.
    /// A brightness below −1 marks a cut-out pixel (drawn in the backdrop's tone, on top of the others).
    var animate: ((Formation, CFTimeInterval) -> Void)?
    init(id: Int, key: String, born: CFTimeInterval) { self.id = id; self.key = key; self.born = born }
}

/// The pixel swarm. Pure simulation in global screen points; rendering is done per display.
///
/// Choreography (docs/02 §5.3): a new effect condenses where it appears — from the middle out, each pixel gliding the
/// last few points into place — or, when another effect just ended nearby, is drawn with that one's pixels, which flow
/// over in one short arc. An effect that ends fades where it is. Nothing streams in from or out to the screen edges.
final class DustField {
    /// How long let-go pixels stay available for the next effect after they faded out, and how far they will travel.
    static let ghostLife: CFTimeInterval = 1.2
    static let handoffReach: CGFloat = 420

    private(set) var pool: [Particle]
    private var free: [Int]
    private(set) var formations: [String: Formation] = [:]
    private var nextId = 1
    let capacity: Int

    init(capacity: Int = 1600) {
        self.capacity = capacity
        pool = Array(repeating: Particle(), count: capacity)
        free = Array((0..<capacity).reversed())
    }

    var activeCount: Int { capacity - free.count }
    var isBusy: Bool {
        if formations.values.contains(where: { ($0.animate != nil && !$0.slow) || $0.ttl != nil }) { return true }
        return pool.contains { $0.phase == .flying || $0.phase == .waiting || $0.flash > 0.01
            || ($0.phase == .settled && (abs($0.alpha - $0.targetAlpha) > 0.01 || $0.pos.distance(to: $0.target) > 0.3)) }
    }
    func has(_ key: String) -> Bool { formations[key] != nil }

    /// Like isBusy, leaving out some formations (the orb while it plays an idle act runs at a calm 30 fps).
    func isBusy(ignoring keys: Set<String>) -> Bool {
        guard !keys.isEmpty else { return isBusy }
        if formations.contains(where: { !keys.contains($0.key) && (($0.value.animate != nil && !$0.value.slow) || $0.value.ttl != nil) }) {
            return true
        }
        let skip = Set(formations.filter { keys.contains($0.key) }.map { $0.value.id })
        return pool.contains { !skip.contains($0.owner) && ($0.phase == .flying || $0.phase == .waiting || $0.flash > 0.01
            || ($0.phase == .settled && (abs($0.alpha - $0.targetAlpha) > 0.01 || $0.pos.distance(to: $0.target) > 0.3))) }
    }

    // MARK: Formation API

    @discardableResult
    func set(_ key: String, points: [CGPoint], hue: SIMD4<Float> = Hue.ion, size: CGFloat = 4,
             ttl: CFTimeInterval? = nil, spawnInPlace: Bool = false, release: Formation.Release = .dissolve,
             bright: [CGFloat]? = nil, animate: ((Formation, CFTimeInterval) -> Void)? = nil,
             now: CFTimeInterval = CACurrentMediaTime()) -> Formation {
        if let f = formations[key] {
            f.hue = hue; f.size = size; f.ttl = ttl.map { (now - f.born) + $0 }; f.animate = animate
            f.release = release
            retarget(f, points: points, bright: bright)
            return f
        }
        let f = Formation(id: nextId, key: key, born: now)
        nextId += 1
        f.hue = hue; f.size = size; f.ttl = ttl; f.spawnInPlace = spawnInPlace; f.release = release; f.animate = animate
        formations[key] = f
        retarget(f, points: points, bright: bright)
        return f
    }

    func update(_ key: String, points: [CGPoint]) {
        guard let f = formations[key] else { return }
        retarget(f, points: points, bright: nil)
    }

    func release(_ key: String) {
        guard let f = formations.removeValue(forKey: key) else { return }
        for idx in f.particles { releaseParticle(idx, mode: f.release) }
    }

    func releaseAll(prefix: String? = nil, except keep: Set<String> = []) {
        for k in Array(formations.keys) where !keep.contains(k) && (prefix == nil || k.hasPrefix(prefix!)) { release(k) }
    }

    // MARK: Internals

    private func retarget(_ f: Formation, points: [CGPoint], bright: [CGFloat]?) {
        let n = min(points.count, capacity)
        f.points = Array(points.prefix(n))
        f.bright = bright.map { Array($0.prefix(n)) } ?? Array(repeating: 0, count: n)
        if f.bright.count < n { f.bright += Array(repeating: 0, count: n - f.bright.count) }

        // Shrink: release extras.
        while f.particles.count > n { releaseParticle(f.particles.removeLast(), mode: f.release) }

        // Existing particles: retarget.
        for (i, idx) in f.particles.enumerated() {
            var p = pool[idx]
            let newT = f.points[i]
            p.hue = f.hue; p.size = f.size; p.bright = f.bright[i]
            if p.phase == .settled && p.target.distance(to: newT) > 90 {
                beginFlight(&p, to: newT, side: f.side, quick: true)
            }
            p.target = newT
            p.targetAlpha = 1
            pool[idx] = p
        }

        // Grow. New pixels come, in this order of preference, from: pixels another effect just let go of nearby (they
        // flow over: the hand-off), this formation's own pixels (it is getting bigger), or nowhere — they condense in
        // place, from the shape's middle outwards.
        guard f.particles.count < n else { return }
        let now = CACurrentMediaTime()
        let existing = f.particles.map { pool[$0].pos }
        var orphans: [Int] = f.spawnInPlace ? [] : pool.indices.filter { i in
            let p = pool[i]
            guard p.owner == -1 else { return false }
            return (p.phase == .ghost && now - p.releasedAt < Self.ghostLife) || (p.phase == .settled && p.targetAlpha == 0)
        }
        let slots = Array(f.particles.count..<n)
        var centroid = CGPoint.zero
        for k in slots { centroid = centroid + f.points[k] }
        centroid = centroid * (1 / CGFloat(slots.count))
        let order = slots.sorted { f.points[$0].distance(to: centroid) < f.points[$1].distance(to: centroid) }
        let span = CGFloat(max(order.count - 1, 1))
        var placed: [Int: Int] = [:]
        for (r, slot) in order.enumerated() {
            let target = f.points[slot]
            let rank = CGFloat(r) / span
            // 1 · hand-off from the nearest let-go pixel within reach
            var best = -1, bestD = CGFloat.greatestFiniteMagnitude
            for (j, i) in orphans.enumerated() {
                let d = pool[i].pos.distance(to: target)
                if d < bestD { bestD = d; best = j }
            }
            if best >= 0 && bestD < Self.handoffReach {
                let idx = orphans.remove(at: best)
                var p = pool[idx]
                if p.phase == .ghost { p.alpha = 0 }
                p.owner = f.id; p.hue = f.hue; p.size = f.size; p.bright = f.bright[slot]
                p.targetAlpha = 1; p.alphaRate = 9; p.settleRate = 22
                beginFlight(&p, to: target, side: f.side, quick: true)
                p.target = target
                pool[idx] = p
                placed[slot] = idx
                continue
            }
            // 2 · a fresh pixel (if the pool is full, reuse a let-go one that was out of reach)
            guard let idx = free.popLast() ?? (orphans.isEmpty ? nil : orphans.removeLast()) else { break }
            var p = Particle()
            p.owner = f.id; p.hue = f.hue; p.size = f.size; p.bright = f.bright[slot]
            p.target = target
            if !f.spawnInPlace, existing.count > 4, let e = existing.min(by: { $0.distance(to: target) < $1.distance(to: target) }) {
                // growing: out of the nearest pixel it already has
                p.pos = e; p.prev = e
                beginFlight(&p, to: target, side: f.side, quick: true)
                p.phase = .waiting
                p.delay = rank * 0.12
            } else {
                // condensing in place: appear a few points off, glide in, a soft flash
                let a = CGFloat.random(in: 0..<(2 * .pi)), d: CGFloat = f.spawnInPlace ? 0 : CGFloat.random(in: 5...12)
                let spawn = target + CGPoint(x: cos(a) * d, y: sin(a) * d)
                p.pos = spawn; p.prev = spawn; p.start = spawn; p.ctrl = spawn; p.dur = 0.18
                p.alpha = 0
                p.phase = .waiting
                p.delay = rank * (f.spawnInPlace ? 0.12 : 0.16) + CGFloat.random(in: 0...0.03)
                if !f.spawnInPlace { p.settleRate = 9; p.pop = 0.3 }
            }
            pool[idx] = p
            placed[slot] = idx
        }
        // keep particles[i] ↔ points[i]: append in slot order, stop at the first slot that got nothing
        for slot in slots {
            guard let idx = placed.removeValue(forKey: slot) else { break }
            f.particles.append(idx)
        }
        for (_, idx) in placed { pool[idx].owner = -1; pool[idx].phase = .hidden; pool[idx].alpha = 0; free.append(idx) }
    }

    private func beginFlight(_ p: inout Particle, to target: CGPoint, side: CGFloat, quick: Bool) {
        let d = p.pos.distance(to: target)
        let mid = CGPoint(x: (p.pos.x + target.x) / 2, y: (p.pos.y + target.y) / 2)
        let dir = d > 0.1 ? CGPoint(x: (target.x - p.pos.x) / d, y: (target.y - p.pos.y) / d) : CGPoint(x: 1, y: 0)
        let perp = CGPoint(x: -dir.y, y: dir.x)
        let k = (quick ? CGFloat.random(in: 0.05...0.14) : CGFloat.random(in: 0.1...0.22)) * side   // gentle arcs
        p.start = p.pos
        p.startAlpha = p.alpha
        p.ctrl = mid + perp * (d * k)
        p.t = 0
        // a calm glide: long enough that even a hand-off across a window reads as a flow, not a dash
        p.dur = quick ? min(max(0.3 + d / 1400, 0.3), 0.62) : min(max(0.38 + d / 1600, 0.38), 0.8)
        p.phase = .flying
    }

    private func releaseParticle(_ idx: Int, mode: Formation.Release) {
        var p = pool[idx]
        p.owner = -1
        if p.phase == .hidden || p.phase == .waiting || p.phase == .ghost {   // never shown: straight back to the pool
            p.phase = .hidden; p.alpha = 0; pool[idx] = p; free.append(idx); return
        }
        p.targetAlpha = 0
        p.phase = .settled
        switch mode {
        case .fade:
            p.alphaRate = 9; p.settleRate = 22
            if p.phase != .settled { p.target = p.pos }
        case .dissolve:   // fade where it stands, drifting a few points apart
            let a = CGFloat.random(in: 0..<(2 * .pi)), d = CGFloat.random(in: 2...6)
            p.target = p.pos + CGPoint(x: cos(a) * d, y: sin(a) * d)
            p.alphaRate = 5.5; p.settleRate = 3
        }
        pool[idx] = p
    }

    // MARK: Simulation

    func step(dt rawDt: CGFloat, now: CFTimeInterval) {
        let dt = min(max(rawDt, 1.0 / 240), 1.0 / 20)
        // Formation lifetimes & animation.
        for (key, f) in formations {
            if let ttl = f.ttl, now - f.born > ttl { release(key); continue }
            if let anim = f.animate {
                anim(f, now - f.born)
                for (i, idx) in f.particles.enumerated() where i < f.points.count {
                    pool[idx].target = f.points[i]
                    pool[idx].bright = i < f.bright.count ? f.bright[i] : 0
                    pool[idx].hue = f.hue
                    pool[idx].alphaRate = f.alphaRate
                    if let a = f.alphas, i < a.count { pool[idx].targetAlpha = a[i] }
                }
            }
        }
        for i in pool.indices where pool[i].phase != .hidden {
            var p = pool[i]
            switch p.phase {
            case .hidden: break
            case .waiting:
                p.delay -= dt
                if p.delay <= 0 { p.phase = p.start == p.ctrl && p.dur <= 0.2 ? .settled : .flying }
                if p.phase == .settled { p.flash = p.pop }
            case .flying:
                p.t += dt / p.dur
                let e = Ease.inOut(p.t)   // eases out of where it was and into where it goes
                p.pos = bezier(p.start, p.ctrl, p.target, e)
                p.alpha = max(min(1, p.t * 6), p.startAlpha) * p.targetAlpha
                if p.t >= 1 { p.phase = .settled; p.pos = p.target; p.flash = 0.55 }
            case .settled:
                let k = 1 - exp(-dt * p.settleRate)
                p.pos = p.pos + (p.target - p.pos) * k
                if p.settleRate < 22 && p.owner != -1 && p.pos.distance(to: p.target) < 0.6 { p.settleRate = 22 }
                p.alpha += (p.targetAlpha - p.alpha) * min(1, dt * p.alphaRate)
                if p.targetAlpha == 0 && p.alpha < 0.02 && p.owner == -1 { p.phase = .ghost; p.alpha = 0; p.releasedAt = now }
            case .ghost:
                if now - p.releasedAt > Self.ghostLife { p.phase = .hidden; free.append(i) }
            }
            p.flash = max(0, p.flash - dt * 5)
            p.vel = (p.pos - p.prev) * (1 / dt)
            p.prev = p.pos
            pool[i] = p
        }
    }

    func instances(in rect: CGRect) -> [DustInstance] {
        let r = rect.insetBy(dx: -40, dy: -40)
        var out: [DustInstance] = [], cuts: [DustInstance] = []
        out.reserveCapacity(min(activeCount, 2048))
        for p in pool where p.phase != .hidden && p.phase != .waiting && p.alpha > 0.005 && r.contains(p.pos) {
            let speed = p.vel.length
            let moving = p.phase == .flying
            let dir = speed > 1 ? CGPoint(x: p.vel.x / speed, y: p.vel.y / speed) : CGPoint(x: 1, y: 0)
            var c = p.hue
            c.w = Float(p.flash * 1.1 + p.bright)
            let inst = DustInstance(
                pos: SIMD2(Float(p.pos.x), Float(p.pos.y)),
                dir: SIMD2(Float(dir.x), Float(dir.y)),
                size: Float(p.size * (moving ? 0.82 : 1)),
                stretch: moving ? Float(min(speed / 1100, 1.8)) : 0,
                alpha: Float(p.alpha),
                glow: Float(p.size * 2.3),
                color: c)
            if p.bright < -1 { cuts.append(inst) } else { out.append(inst) }
        }
        return out + cuts   // cut-outs (Genie's eyes) go on top
    }

    private func bezier(_ a: CGPoint, _ c: CGPoint, _ b: CGPoint, _ t: CGFloat) -> CGPoint {
        let u = 1 - t
        return CGPoint(x: u * u * a.x + 2 * u * t * c.x + t * t * b.x, y: u * u * a.y + 2 * u * t * c.y + t * t * b.y)
    }
}

// MARK: - Shape builders (global points)

enum Shapes {
    /// Four L-shaped corners just outside `rect` (06 §4.1).
    static func reticle(_ rect: CGRect, arm: CGFloat = 24, offset: CGFloat = 6, spacing: CGFloat = 6) -> [CGPoint] {
        let r = rect.insetBy(dx: -offset, dy: -offset)
        let x0 = Geo.snap(r.minX, 3), y0 = Geo.snap(r.minY, 3), x1 = Geo.snap(r.maxX, 3), y1 = Geo.snap(r.maxY, 3)
        let a = min(arm, (x1 - x0) / 2.5, (y1 - y0) / 2.5)
        let n = max(Int((a / spacing).rounded()), 1)
        var pts: [CGPoint] = []
        for (cx, cy, sx, sy) in [(x0, y0, 1.0, 1.0), (x1, y0, -1.0, 1.0), (x1, y1, -1.0, -1.0), (x0, y1, 1.0, -1.0)] {
            pts.append(CGPoint(x: cx, y: cy))
            for k in 1...n {
                pts.append(CGPoint(x: cx + CGFloat(sx) * CGFloat(k) * spacing, y: cy))
                pts.append(CGPoint(x: cx, y: cy + CGFloat(sy) * CGFloat(k) * spacing))
            }
        }
        return pts
    }

    /// Points along the perimeter, clockwise from top-left.
    static func outline(_ rect: CGRect, spacing: CGFloat) -> [CGPoint] {
        let per = 2 * (rect.width + rect.height)
        let n = max(Int(per / spacing), 8)
        return (0..<n).map { perimeterPoint(rect, CGFloat($0) / CGFloat(n)) }
    }
    static func perimeterPoint(_ r: CGRect, _ u: CGFloat) -> CGPoint {
        let per = 2 * (r.width + r.height)
        var d = (u - floor(u)) * per
        if d < r.width { return CGPoint(x: r.minX + d, y: r.minY) }; d -= r.width
        if d < r.height { return CGPoint(x: r.maxX, y: r.minY + d) }; d -= r.height
        if d < r.width { return CGPoint(x: r.maxX - d, y: r.maxY) }; d -= r.width
        return CGPoint(x: r.minX, y: r.maxY - d)
    }

    static func underline(_ rect: CGRect, spacing: CGFloat = 6) -> [CGPoint] {
        let y = Geo.snap(rect.maxY + 4, 3)
        let n = max(Int(rect.width / spacing), 2)
        return (0...n).map { CGPoint(x: rect.minX + CGFloat($0) * rect.width / CGFloat(n), y: y) }
    }

    static func hline(y: CGFloat, from x0: CGFloat, to x1: CGFloat, spacing: CGFloat = 6) -> [CGPoint] {
        let n = max(Int((x1 - x0) / spacing), 1)
        return (0...n).map { CGPoint(x: x0 + CGFloat($0) * (x1 - x0) / CGFloat(n), y: y) }
    }

    static func ring(_ c: CGPoint, radius: CGFloat, count: Int, phase: CGFloat = 0) -> [CGPoint] {
        (0..<count).map {
            let a = phase + CGFloat($0) / CGFloat(count) * .pi * 2
            return CGPoint(x: c.x + cos(a) * radius, y: c.y + sin(a) * radius)
        }
    }

    static func grid(_ rect: CGRect, maxCount: Int = 420) -> [CGPoint] {
        let spacing = max(12, (rect.area / CGFloat(maxCount)).squareRoot())
        var pts: [CGPoint] = []
        var y = rect.minY + spacing / 2
        while y < rect.maxY {
            var x = rect.minX + spacing / 2
            while x < rect.maxX { pts.append(CGPoint(x: x, y: y)); x += spacing }
            y += spacing
        }
        return pts
    }

    static func text(_ s: String, at origin: CGPoint, cell: CGFloat) -> [CGPoint] {
        PixelFont.bitmap(for: s).points(origin: origin, cell: cell)
    }
}
