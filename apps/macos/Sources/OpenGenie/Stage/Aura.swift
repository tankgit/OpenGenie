import AppKit
import simd

struct AuraUniforms {
    var size: SIMD2<Float> = .zero
    var time: Float = 0
    var baseAlpha: Float = 0
    var sigma: Float = 10
    var coreAlpha: Float = 0.4
    var flow: Float = 0
    var cornerRadius: Float = 0
    var notch: SIMD4<Float> = .zero
    var c0 = Hue.ion, c1 = Hue.tide, c2 = Hue.ion, c3 = Hue.orchid
    var lobe0: SIMD4<Float> = .zero, lobe1: SIMD4<Float> = .zero, lobe2: SIMD4<Float> = .zero, lobe3: SIMD4<Float> = .zero
    var lobeCount: Int32 = 0
    var bottomBias: Float = 1
    var pad0: Float = 0
    var pad1: Float = 0
}

/// Edge glow state machine (02 §4). Values ease toward per-mode targets every frame.
final class Aura {
    enum Mode: String { case off, ambient, attentive, engaged, working, thinking, confirm }

    struct Lobe { var point: CGPoint; var radius: CGFloat; var strength: CGFloat }

    var mode: Mode = .ambient
    var speaking = false
    private var lobeTargets: [String: Lobe] = [:]
    private var lobeCurrent: [String: Lobe] = [:]

    private var base: CGFloat = 0
    private var sigma: CGFloat = 10
    private var core: CGFloat = 0.3
    private var bottomBias: CGFloat = 1
    private var flowSpeed: CGFloat = 1 / 40
    private(set) var flowPhase: CGFloat = 0
    private var palette: [SIMD4<Float>] = [Hue.ion, Hue.tide, Hue.ion, Hue.orchid]

    func setLobe(_ key: String, at p: CGPoint, strength: CGFloat = 0.55, radius: CGFloat = 220) {
        lobeTargets[key] = Lobe(point: p, radius: radius, strength: strength)
        if lobeCurrent[key] == nil { lobeCurrent[key] = Lobe(point: p, radius: radius, strength: 0) }
    }
    func removeLobe(_ key: String) { lobeTargets[key] = nil }

    private struct Target { var base, sigma, core, bottom, flow: CGFloat; var pal: [SIMD4<Float>] }

    private var target: Target {
        let calm = [Hue.ion, Hue.tide, Hue.ion, Hue.orchid]
        switch mode {
        case .off: return Target(base: 0, sigma: 8, core: 0, bottom: 1, flow: 1 / 60, pal: calm)
        case .ambient: return Target(base: 0.13, sigma: 10, core: 0.35, bottom: 1, flow: 1 / 40, pal: calm.map(desat))
        case .attentive: return Target(base: 0.28, sigma: 22, core: 0.5, bottom: 0.35, flow: 1 / 20, pal: calm)
        case .engaged:
            return speaking
                ? Target(base: 0.42, sigma: 38, core: 0.6, bottom: 0, flow: 1 / 10, pal: [Hue.ember, Hue.orchid, Hue.ember, Hue.ion])
                : Target(base: 0.36, sigma: 32, core: 0.55, bottom: 0, flow: 1 / 14, pal: calm)
        case .working: return Target(base: 0.32, sigma: 26, core: 0.5, bottom: 0, flow: 1 / 7, pal: [Hue.tide, Hue.ion, Hue.tide, Hue.ion])
        case .thinking: return Target(base: 0.34, sigma: 28, core: 0.55, bottom: 0, flow: 1 / 2.2, pal: [Hue.orchid, Hue.ion, Hue.orchid, Hue.ember])
        case .confirm: return Target(base: 0.42, sigma: 34, core: 0.6, bottom: 0, flow: 1 / 30, pal: [Hue.ember, Hue.ember, Hue.orchid, Hue.ember])
        }
    }

    private func desat(_ c: SIMD4<Float>) -> SIMD4<Float> {
        let l = 0.3 * c.x + 0.59 * c.y + 0.11 * c.z
        return SIMD4(c.x * 0.45 + l * 0.55, c.y * 0.45 + l * 0.55, c.z * 0.45 + l * 0.55, 0)
    }

    /// True while something visibly changes faster than the ambient drift.
    private(set) var isLively = false

    func step(dt: CGFloat) {
        let t = target
        let k = 1 - exp(-dt * 4.5)
        func ease(_ v: inout CGFloat, _ to: CGFloat) { v += (to - v) * k }
        let before = base + sigma + core
        ease(&base, t.base); ease(&sigma, t.sigma); ease(&core, t.core); ease(&bottomBias, t.bottom); ease(&flowSpeed, t.flow)
        flowPhase = (flowPhase + flowSpeed * dt).truncatingRemainder(dividingBy: 1)
        for i in 0..<4 { palette[i] += (t.pal[i] - palette[i]) * Float(k) }
        var lobesMoving = false
        for (key, cur) in lobeCurrent {
            let tgt = lobeTargets[key] ?? Lobe(point: cur.point, radius: cur.radius, strength: 0)
            var c = cur
            c.point = c.point + (tgt.point - c.point) * (1 - exp(-dt * 6))
            c.strength += (tgt.strength - c.strength) * (1 - exp(-dt * 5))
            c.radius += (tgt.radius - c.radius) * k
            if abs(c.strength - tgt.strength) > 0.005 || c.point.distance(to: tgt.point) > 0.5 { lobesMoving = true }
            if lobeTargets[key] == nil && c.strength < 0.005 { lobeCurrent[key] = nil } else { lobeCurrent[key] = c }
        }
        isLively = abs((base + sigma + core) - before) > 0.0005 || lobesMoving || flowSpeed > 1 / 12
    }

    func uniforms(displayFrame: CGRect, notch: SIMD4<Float>, cornerRadius: CGFloat, time: Double) -> AuraUniforms {
        var u = AuraUniforms()
        u.size = SIMD2(Float(displayFrame.width), Float(displayFrame.height))
        u.time = Float(time.truncatingRemainder(dividingBy: 10_000))
        u.baseAlpha = Float(base)
        u.sigma = Float(sigma)
        u.coreAlpha = Float(core)
        u.flow = Float(flowPhase)
        u.cornerRadius = Float(cornerRadius)
        u.notch = notch
        u.c0 = palette[0]; u.c1 = palette[1]; u.c2 = palette[2]; u.c3 = palette[3]
        u.bottomBias = Float(bottomBias)
        // Project lobes onto this display's border, in local coordinates.
        let local = lobeCurrent.values
            .filter { $0.strength > 0.005 }
            .compactMap { l -> SIMD4<Float>? in
                guard displayFrame.insetBy(dx: -200, dy: -200).contains(l.point) else { return nil }
                let lp = CGPoint(x: l.point.x - displayFrame.minX, y: l.point.y - displayFrame.minY)
                let edge = Geo.nearestEdgePoint(of: CGRect(origin: .zero, size: displayFrame.size), from: lp)
                return SIMD4(Float(edge.x), Float(edge.y), Float(l.radius), Float(l.strength))
            }
            .sorted { $0.w > $1.w }
        let slots = Array(local.prefix(4))
        u.lobeCount = Int32(slots.count)
        if slots.count > 0 { u.lobe0 = slots[0] }
        if slots.count > 1 { u.lobe1 = slots[1] }
        if slots.count > 2 { u.lobe2 = slots[2] }
        if slots.count > 3 { u.lobe3 = slots[3] }
        return u
    }

    var visible: Bool { base > 0.004 || !lobeCurrent.isEmpty }
}
