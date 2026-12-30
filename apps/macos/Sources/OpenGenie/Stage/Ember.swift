import AppKit
import simd

/// Genie's home presence (02 §5.1, rev. 2026-12-03): a small pixel orb with cut-out eyes.
/// It breathes and blinks, glances at what matters (the pointer, its own ghost hand), listens with a ring that
/// ripples to the user's voice, speaks with pixel sound bars streaming out of its sides, and plays short emotes
/// at the right moments (a nod when it takes a task, a hop when it's done, a shake when it failed …).
///
/// Everything is drawn with ordinary dust particles in four formations, recomputed once per frame by `update`:
///   ember       the body: a 51-pixel disc on a 3 pt grid
///   ember.eyes  8 cut-out pixels drawn on top (dark on luminous pixels, light on ink pixels)
///   ember.ring  listening ring, swelling and rippling with the mic level
///   ember.wave  speaking bars, five columns per side, fed by Genie's own speech envelope
///   ember.lens  the detective's magnifying glass over the right eye while Genie looks at the screen
///   ember.mute  red pixel lines at both sides while it cannot hear (the mic is off)
///   ember.orbit a small comet circling the orb while it is connecting
///
/// Senses show on the face: ×× eyes when it cannot see (no video), "···" eyes bouncing while connecting.
final class Ember {
    enum Emote: String { case hello, happy, nod, shake, oops, surprise, wiggle, look }
    /// Idle acts (docs/02 §5.7): little scenes it plays on its own while nobody needs it. `music` starts by itself
    /// while a music app is playing; the others come up at random (设置 › 形象 › 待机小动作).
    enum Act: String, CaseIterable {
        case music, sing, read, game, juggle, bubble, coffee, stars, yoyo, stretch
        var title: String {
            switch self {
            case .music: return "听歌"
            case .sing: return "哼歌"
            case .read: return "看书"
            case .game: return "打游戏"
            case .juggle: return "抛球"
            case .bubble: return "吹泡泡"
            case .coffee: return "喝咖啡"
            case .stars: return "看星星"
            case .yoyo: return "玩悠悠球"
            case .stretch: return "伸懒腰"
            }
        }
    }
    enum Eye { case open, wide, closed, happy, sad, tight, dot, x, dots, detective }

    /// What Genie can perceive right now (set by the app about twice a second).
    struct Senses: Equatable { var hearing = true; var seeing = true; var connecting = false }

    static let keys: Set<String> = ["ember", "ember.eyes", "ember.ring", "ember.wave", "ember.lens", "ember.mute", "ember.orbit", "ember.zzz",
                                    "ember.prop", "ember.fx"]
    private static let eyeCount = 10, lensRing = 16, lensHandle = 4, orbitCount = 6
    static let cell: CGFloat = 3

    // MARK: Inputs (set by the stage, the voice path and the mist)

    var mode: Aura.Mode = .ambient {
        didSet {
            guard mode != oldValue else { return }
            touch()
            // Taking on a task: a quick nod ("got it") before the thinking pose.
            if mode == .thinking && oldValue != .working { play(.nod) }
        }
    }

    /// Mic level 0…1 (~20 Hz, echo-cancelled).
    func hear(_ level: Float) {
        rawHear = CGFloat(level); heardAt = CACurrentMediaTime()
        if level > 0.35 { touch() }
    }
    /// Text is being said between `start` and `start + duration` (a stand-in envelope when there is no audio).
    func talk(from start: CFTimeInterval, duration: Double) {
        let now = CACurrentMediaTime()
        talkWindows.removeAll { $0.end < now - 1 }
        talkWindows.append(TalkWindow(start: start, end: start + max(duration, 0.3), seed: CGFloat.random(in: 0...6)))
        touch()
    }
    func quiet() { talkWindows.removeAll() }

    var senses = Senses() {
        didSet {
            guard senses != oldValue else { return }
            // losing sight: a wince before the ×× · getting it back: eyes pop open
            if oldValue.seeing && !senses.seeing && !senses.connecting { play(.oops) }
            if !oldValue.seeing && senses.seeing { play(.surprise) }
            touch(); Stage.shared.wake()
        }
    }
    /// Genie is actively looking at the screen (a screenshot, OCR, the element tree): the detective look for a moment.
    func peek(for seconds: Double = 1.8) {
        let now = CACurrentMediaTime()
        if now > peekUntil { peekStart = now }
        peekUntil = max(peekUntil, now + seconds)
        touch(); Stage.shared.wake()
    }
    /// The pointer rests on the orb (OrbHandle): it perks up, eyes wide, and leans in a little.
    var hovered = false { didSet { if hovered != oldValue { touch(); Stage.shared.wake() } } }
    /// Look at a point for a while (the ghost hand, a frame being drawn).
    func look(at p: CGPoint, for seconds: Double = 2) { lookTarget = p; lookUntil = CACurrentMediaTime() + seconds; touch() }
    func play(_ e: Emote) {
        // .look / .wiggle are the orb's own idle fidgets (every 24–48 s): they must not reset the user's idle clock,
        // or the orb is never still long enough to get sleepy. Real events (a hello, a done hop) do reset it.
        if e != .surprise && e != .look && e != .wiggle {
            sleepy = false; asleep = false; lastActive = CACurrentMediaTime()
        }
        emote = e; emoteStart = CACurrentMediaTime()
        Stage.shared.wake()
    }

    /// The user reached for Genie (typed, clicked, pointed, pressed a card button): reset the idle clock.
    func activity() { touch(); Stage.shared.wake() }

    /// The user dragged the orb somewhere: move its body (the formations follow on the next frame).
    func move(to c: CGPoint) {
        center = c
        lastMouse = Geo.mouse()
        Stage.shared.wake()
    }

    var presentationCenter: CGPoint { center }

    // MARK: State

    private struct Pose { var off = CGPoint.zero; var sx: CGFloat = 1; var sy: CGFloat = 1; var rot: CGFloat = 0 }
    private struct TalkWindow { var start: CFTimeInterval; var end: CFTimeInterval; var seed: CGFloat }

    private unowned let dust: DustField
    /// The dust it is drawn in (the render test puts the sense fan in the same field).
    var dustField: DustField { dust }
    private(set) var shown = false
    private var center = CGPoint.zero

    private var rawHear: CGFloat = 0, heardAt: CFTimeInterval = 0, hearLvl: CGFloat = 0, lastHeard: CFTimeInterval = 0
    private var listenAmt: CGFloat = 0, talkAmt: CGFloat = 0, hoverAmt: CGFloat = 0
    private var peekStart: CFTimeInterval = -10, peekUntil: CFTimeInterval = 0
    private var lensAmt: CGFloat = 0, muteAmt: CGFloat = 0, connectAmt: CGFloat = 0
    private var talkWindows: [TalkWindow] = []
    private var lookTarget: CGPoint?, lookUntil: CFTimeInterval = 0
    private var emote: Emote?, emoteStart: CFTimeInterval = 0
    private var blinkAt: CFTimeInterval = CACurrentMediaTime() + 2.5, blinkStart: CFTimeInterval = -10, doubleBlink = false
    private var fidgetAt: CFTimeInterval = CACurrentMediaTime() + 30
    private var lastActive: CFTimeInterval = CACurrentMediaTime()
    private var sleepy = false
    /// Deep sleep: a good while after sleepy, with no one around. Woken by any touch (see `touch`).
    private var asleep = false
    /// Seconds of quiet before the orb dozes off (on top of the 90 s it takes to get sleepy).
    private var asleepAfter: CFTimeInterval = 300
    private var lastMouse = CGPoint.zero, mouseMovedAt: CFTimeInterval = 0
    private var gaze = CGPoint.zero, gazeChangedAt: CFTimeInterval = 0
    private var hue = Hue.ion

    // Per-frame outputs read by the formations' animate closures.
    private var bodyPts: [CGPoint] = [], bodyBright: [CGFloat] = [], bodyAlpha: [CGFloat] = []
    private var eyePts: [CGPoint] = [], eyeAlpha: [CGFloat] = []
    private var ringPts: [CGPoint] = [], ringBright: [CGFloat] = [], ringAlpha: [CGFloat] = []
    private var wavePts: [CGPoint] = [], waveBright: [CGFloat] = [], waveAlpha: [CGFloat] = []
    private var lensPts: [CGPoint] = [], lensBright: [CGFloat] = [], lensAlpha: [CGFloat] = []
    private var mutePts: [CGPoint] = [], muteAlpha: [CGFloat] = []
    private var orbitPts: [CGPoint] = [], orbitBright: [CGFloat] = [], orbitAlpha: [CGFloat] = []
    private var zzzPts: [CGPoint] = [], zzzBright: [CGFloat] = [], zzzAlpha: [CGFloat] = []

    // Idle acts: what is playing, its props (headphones, a book, a game…) and their small effects (notes, sparkles…)
    private(set) var act: Act?
    var acting: Bool { act != nil }
    /// Random acts may start on their own (the offscreen render test turns this off).
    static var actsAllowed = true
    private var actStart: CFTimeInterval = 0, actUntil: CFTimeInterval = 0
    private var actPreview = false, lastAct: Act?
    /// A plugin act (PluginActs) playing: its props' colour, and its id so it isn't picked twice in a row.
    private var actTint: SIMD4<Float>?, actPlugin: String?, lastPluginAct: String?
    private var nextActAt: CFTimeInterval = CACurrentMediaTime() + 45
    private var sleepyHoldUntil: CFTimeInterval = 0
    /// Something on the face or body is moving fast (blink, emote, talk…): the stage runs at full rate.
    private(set) var lively = false
    private static let propN = 72, fxN = 36
    private var propPts: [CGPoint] = [], propBright: [CGFloat] = [], propAlpha: [CGFloat] = []
    private var fxPts: [CGPoint] = [], fxBright: [CGFloat] = [], fxAlpha: [CGFloat] = []
    private var propHue = Hue.ember, fxHue = Hue.ember
    private static let noteGlyph: [CGPoint] = [CGPoint(x: 1, y: 0), CGPoint(x: 2, y: 0), CGPoint(x: 1, y: 1), CGPoint(x: 3, y: 1),
                                               CGPoint(x: 1, y: 2), CGPoint(x: 0, y: 3), CGPoint(x: 1, y: 3), CGPoint(x: 0, y: 4),
                                               CGPoint(x: 1, y: 4)]
    private static let cross: [CGPoint] = [.zero, CGPoint(x: 1, y: 0), CGPoint(x: -1, y: 0), CGPoint(x: 0, y: 1), CGPoint(x: 0, y: -1)]
    private static let zGlyph: [CGPoint] = PixelFont.bitmap(for: "Z").points(origin: .zero, cell: 1)

    private static let disc: [CGPoint] = {
        var out: [CGPoint] = []
        for dy in -4...4 { for dx in -4...4 where dx * dx + dy * dy <= 20 { out.append(CGPoint(x: dx, y: dy)) } }
        return out
    }()
    private static let ringCount = 22
    private static let waveCols = 5, waveRows = 5

    init(dust: DustField) { self.dust = dust }

    // MARK: Show / hide

    func show(at c: CGPoint) {
        center = c
        lastMouse = Geo.mouse()
        update(now: CACurrentMediaTime(), dt: 1 / 60)
        let size = Ember.cell * 0.87
        dust.set("ember", points: bodyPts, hue: hue, size: size, spawnInPlace: true, release: .fade, bright: bodyBright) { [unowned self] f, _ in
            f.points = self.bodyPts; f.bright = self.bodyBright; f.alphas = self.bodyAlpha; f.hue = self.hue
        }
        dust.set("ember.eyes", points: eyePts, hue: hue, size: Ember.cell * 1.04, spawnInPlace: true, release: .fade,
                 bright: Array(repeating: -3, count: eyePts.count)) { [unowned self] f, _ in
            f.points = self.eyePts; f.alphas = self.eyeAlpha
        }
        dust.set("ember.ring", points: ringPts, hue: Hue.tide, size: 2.1, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.ringPts; f.bright = self.ringBright; f.alphas = self.ringAlpha; f.hue = Hue.tide
        }
        dust.set("ember.wave", points: wavePts, hue: Hue.ember, size: 2.3, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.wavePts; f.bright = self.waveBright; f.alphas = self.waveAlpha; f.hue = Hue.ember
        }
        dust.set("ember.lens", points: lensPts, hue: Hue.ember, size: 2.2, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.lensPts; f.bright = self.lensBright; f.alphas = self.lensAlpha; f.hue = Hue.ember
        }
        dust.set("ember.mute", points: mutePts, hue: Hue.danger, size: 2.7, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.mutePts; f.alphas = self.muteAlpha
        }
        dust.set("ember.orbit", points: orbitPts, hue: Hue.ion, size: 2.2, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.orbitPts; f.bright = self.orbitBright; f.alphas = self.orbitAlpha; f.hue = Hue.ion
        }
        dust.set("ember.zzz", points: zzzPts, hue: Hue.tide, size: 1.9, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.zzzPts; f.bright = self.zzzBright; f.alphas = self.zzzAlpha; f.hue = Hue.tide
        }
        dust.set("ember.prop", points: propPts, hue: propHue, size: Ember.cell * 0.62, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.propPts; f.bright = self.propBright; f.alphas = self.propAlpha; f.hue = self.propHue
        }
        dust.set("ember.fx", points: fxPts, hue: fxHue, size: 1.75, spawnInPlace: true, release: .fade) { [unowned self] f, _ in
            f.points = self.fxPts; f.bright = self.fxBright; f.alphas = self.fxAlpha; f.hue = self.fxHue
        }
        for k in Ember.keys { dust.formations[k]?.alphaRate = k == "ember" || k == "ember.eyes" ? 14 : 18 }
        // start hidden helpers fully transparent
        shown = true
    }

    func hide() {
        shown = false
        for k in Ember.keys { dust.release(k) }
    }

    // MARK: Frame

    func update(now: CFTimeInterval, dt rawDt: CGFloat) {
        let dt = min(max(rawDt, 1 / 240), 1 / 20)
        let t = CGFloat(now.truncatingRemainder(dividingBy: 3600))

        // ---- inputs
        if now - heardAt > 0.15 { rawHear = 0 }
        let tc: CGFloat = rawHear > hearLvl ? 0.03 : 0.25
        hearLvl += (rawHear - hearLvl) * (1 - exp(-dt / tc))
        let env = speech(at: now)
        talkAmt += ((env != nil ? 1 : 0) - talkAmt) * min(1, dt * 7)
        let e = (env ?? 0) * talkAmt
        // The user's voice: ignore leftovers while Genie itself talks, unless it is a clear barge-in.
        // 0.3 ≈ −38 dBFS, the same speech threshold the duplex front uses; below that it is room noise.
        if hearLvl > 0.3 && (talkAmt < 0.3 || hearLvl > 0.5) { lastHeard = now }
        listenAmt += ((now - lastHeard < 0.9 ? 1 : 0) - listenAmt) * min(1, dt * 6)

        let m = Geo.mouse()
        if m.distance(to: lastMouse) > 2 {
            lastMouse = m; mouseMovedAt = now
            if m.distance(to: center) < 420 { touch(now) }
        }
        if !sleepy && act == nil && now >= sleepyHoldUntil && mode == .ambient && emote == nil && talkAmt < 0.01 && listenAmt < 0.01
            && now - lastActive > 90 { sleepy = true }
        // A long silence after that: the orb falls asleep for real, with little z's drifting up (see the zzz points below).
        if sleepy && !asleep && now - lastActive > asleepAfter { asleep = true; Stage.shared.wake() }
        if asleep && !sleepy { asleep = false }

        // ---- idle acts (docs/02 §5.7): only while nothing needs the orb; anything that does ends the act
        let calm = mode == .ambient && emote == nil && talkAmt < 0.01 && listenAmt < 0.01 && !hovered
            && now >= peekUntil && !senses.connecting && !(lookTarget != nil && now < lookUntil)
        let music = Prefs.musicAct && MusicWatch.shared.playing
        if let a = act {
            let over = (a == .music && !actPreview && actPlugin == nil) ? !music : now >= actUntil
            if !calm || over { endAct(now) }
        }
        if act == nil && calm {
            if music {
                startAct(.music, now: now, until: .infinity, preview: false)   // a song wakes it up, even from sleep
            } else if Ember.actsAllowed && Prefs.idleActs && !asleep && now >= nextActAt {
                // the built-in acts plus the plugins' (docs/11 §4.2: data only — a base act, a length, a prop colour)
                let builtin: [(Act, PluginActs.Entry?)] = Act.allCases.filter { $0 != .music && $0 != lastAct }.map { ($0, nil) }
                let plugins: [(Act, PluginActs.Entry?)] = PluginActs.all.filter { $0.id != lastPluginAct }.map { ($0.base, $0) }
                if let (a, e) = (builtin + plugins).randomElement() {
                    let len = e?.duration ?? Prefs.idleActLength
                    startAct(a, now: now, until: now + max(4, len * Double.random(in: 0.85...1.15)), preview: false, plugin: e)
                }
            }
        }
        if act != nil { sleepy = false; asleep = false }   // awake while it plays (the user's idle clock keeps running)

        // ---- idle life: blinks and the occasional fidget
        if !sleepy && now >= blinkAt {
            blinkStart = now
            doubleBlink = !doubleBlink && Double.random(in: 0...1) < 0.2
            blinkAt = now + (doubleBlink ? 0.3 : Double.random(in: 2.6...6.2))
        }
        if mode == .ambient && !sleepy && act == nil && emote == nil && talkAmt < 0.01 && listenAmt < 0.01 && now >= fidgetAt {
            play(Bool.random() ? .look : .wiggle)
            fidgetAt = now + Double.random(in: 24...48)
        }

        // ---- pose
        var pose = Pose()
        let period: CGFloat = asleep ? 8.6 : sleepy ? 6.5 : 4.2
        let breath = 0.5 + 0.5 * sin(t * 2 * .pi / period)
        pose.sx = 1 + 0.03 * breath; pose.sy = pose.sx
        var eye: Eye = .open
        var wantGaze = CGPoint.zero
        func gazeAt(_ p: CGPoint) -> CGPoint {
            let d = p - center, l = max(d.length, 1)
            return CGPoint(x: max(-1, min(1, d.x / l * 1.6)), y: max(-1, min(1, d.y / l * 1.6)))
        }
        let looking = lookTarget != nil && now < lookUntil
        let peeking = now < peekUntil
        let connecting = senses.connecting
        lensAmt += ((peeking ? 1 : 0) - lensAmt) * min(1, dt * (peeking ? 10 : 6))
        connectAmt += ((connecting ? 1 : 0) - connectAmt) * min(1, dt * 5)
        switch mode {
        case .thinking:
            wantGaze = CGPoint(x: sin(t * 0.95) > 0 ? 1 : -1, y: -1)
            pose.rot += 0.06 * sin(t * 1.3)
        case .working:
            eye = .dot
            if looking, let p = lookTarget { wantGaze = gazeAt(p) }
            pose.off.y += 0.7 * sin(t * 3.2)
        case .confirm:
            eye = .wide
            pose.rot += 0.17
            pose.off.y += 0.8 * sin(t * 2.2)
        case .attentive:
            eye = .wide
            wantGaze = gazeAt(m)
        default:
            if looking, let p = lookTarget { wantGaze = gazeAt(p) }
            else if now - mouseMovedAt < 4.0 { wantGaze = gazeAt(m) }   // follow the pointer anywhere on the desktop
        }
        if looking && mode != .thinking, let p = lookTarget { wantGaze = gazeAt(p) }

        // speaking: the body swells with each syllable
        pose.sx += 0.07 * e; pose.sy += 0.09 * e; pose.off.y -= 1.3 * e
        // listening: eyes wide open, a small attentive dip with the user's voice
        if listenAmt > 0.3 && (eye == .open || eye == .dot) { eye = .wide }
        pose.off.y += 1.0 * hearLvl * listenAmt

        if sleepy { eye = .closed; pose.off.y += 1 }
        if let a = act { actPose(a, u: CGFloat(now - actStart), pose: &pose, eye: &eye, gaze: &wantGaze) }

        // hovered: perk up
        hoverAmt += ((hovered ? 1 : 0) - hoverAmt) * min(1, dt * 12)
        pose.sx += 0.07 * hoverAmt; pose.sy += 0.07 * hoverAmt
        if hovered && !sleepy && (eye == .open || eye == .dot) { eye = .wide }

        if let em = emote {
            let s = CGFloat(now - emoteStart)
            if s > Ember.duration(em) { emote = nil } else { apply(em, s, &pose, &eye, &wantGaze) }
        }

        // ---- senses on the face (emote faces like happy / sad / tight win; sleep wins)
        let neutral = [Eye.open, .wide, .dot].contains(eye)
        if peeking && !sleepy && (neutral || emote == nil) {
            // the detective: squint one eye, the other big under the lens, scanning the screen
            eye = .detective
            let ps = CGFloat(now - peekStart)
            wantGaze = CGPoint(x: ps < 0.35 ? 0 : (sin(ps * 2.1) > 0.25 ? 1 : (sin(ps * 2.1) < -0.25 ? -1 : 0)), y: 0)
            pose.rot += 0.07 * lensAmt
            pose.off.y -= 0.8 * lensAmt
        } else if connecting && !sleepy && neutral {
            eye = .dots
            wantGaze = .zero
        } else if !senses.seeing && !connecting && neutral {
            eye = .x
        }
        let bs = CGFloat(now - blinkStart)
        if bs < 0.17 && bs > 0.03 && bs < 0.14 && [.open, .wide, .dot].contains(eye) { eye = .closed }
        let muted = !senses.hearing && !connecting
        muteAmt += ((muted ? 1 : 0) - muteAmt) * min(1, dt * 6)

        // gaze moves in whole cells, with a little hysteresis so it doesn't flicker on a boundary
        func q(_ v: CGFloat, _ prev: CGFloat) -> CGFloat { abs(v - prev) < 0.75 ? prev : (v > 0.5 ? 1 : v < -0.5 ? -1 : 0) }
        let g = CGPoint(x: q(wantGaze.x, gaze.x), y: q(wantGaze.y, gaze.y))
        if g != gaze { gaze = g; gazeChangedAt = now }

        // ---- colour: calm ion; orchid while thinking, tide while working or listening, warm while speaking
        var target: SIMD4<Float>
        switch mode {
        case .thinking: target = Hue.orchid
        case .working: target = Hue.tide
        case .confirm: target = Hue.ember
        default: target = Hue.ion
        }
        target = simd_mix(target, Hue.tide, SIMD4(repeating: Float(listenAmt * 0.8)))
        target = simd_mix(target, Hue.ember, SIMD4(repeating: Float(talkAmt * 0.7)))
        target = simd_mix(target, SIMD4<Float>(0.56, 0.6, 0.76, 0), SIMD4(repeating: Float(connectAmt * 0.55)))
        hue += (target - hue) * Float(min(1, dt * 4))
        hue.w = 0

        // ---- body
        let n = Ember.disc.count
        if bodyPts.count != n { bodyPts = Array(repeating: .zero, count: n); bodyBright = Array(repeating: 0, count: n); bodyAlpha = Array(repeating: 1, count: n) }
        let glowBase = (asleep ? -0.5 : sleepy ? -0.3 : 0.18 * breath) + 0.55 * e + 0.3 * hearLvl * listenAmt + emoteGlow(now) - 0.22 * connectAmt
        for (i, c) in Ember.disc.enumerated() {
            bodyPts[i] = place(c, pose)
            let r = (c.x * c.x + c.y * c.y).squareRoot()
            let rim = r > 3.9   // the outermost ring of pixels has less glow around it; soften it so it doesn't read as a row of teeth
            bodyBright[i] = glowBase + (r < 2.2 ? 0.12 : 0) - (rim ? 0.12 : 0)
            bodyAlpha[i] = (asleep ? 0.62 : sleepy ? 0.8 : 1) * (rim ? 0.72 : 1)
        }

        // ---- eyes (left eye defined, right eye mirrored)
        let cells = Ember.eyeLayout(eye, t)
        let en = Ember.eyeCount
        if eyePts.count != en { eyePts = Array(repeating: .zero, count: en); eyeAlpha = Array(repeating: 1, count: en) }
        for k in 0..<en {
            let c = cells[min(k, cells.count - 1)]
            eyePts[k] = place(CGPoint(x: c.x + gaze.x, y: c.y + gaze.y), pose)
            eyeAlpha[k] = k < cells.count ? (asleep ? 0.6 : sleepy ? 0.8 : 1) : 0   // spare slots stay invisible (stacked cut-outs look heavier)
        }

        // ---- the detective's lens: a gold ring around the right eye with a handle out to the lower right
        let ln = Ember.lensRing + Ember.lensHandle
        if lensPts.count != ln { lensPts = Array(repeating: center, count: ln); lensBright = Array(repeating: 0, count: ln); lensAlpha = Array(repeating: 0, count: ln) }
        let lc = CGPoint(x: 2.5 + gaze.x, y: -0.5 + gaze.y)
        let lr = 2.45 * (0.45 + 0.55 * lensAmt)
        let glint = CGFloat(now - peekStart) * 3.4
        for i in 0..<Ember.lensRing {
            let a = CGFloat(i) / CGFloat(Ember.lensRing) * 2 * .pi
            lensPts[i] = place(CGPoint(x: lc.x + cos(a) * lr, y: lc.y + sin(a) * lr), pose)
            let d = abs(atan2(sin(a - glint), cos(a - glint)))   // distance to the travelling glint
            lensBright[i] = 0.25 + 0.75 * max(0, 1 - d / 0.9)
            lensAlpha[i] = lensAmt
        }
        for j in 0..<Ember.lensHandle {
            let r = lr + 0.9 + CGFloat(j) * 0.75
            lensPts[Ember.lensRing + j] = place(CGPoint(x: lc.x + cos(0.85) * r, y: lc.y + sin(0.85) * r), pose)
            lensBright[Ember.lensRing + j] = 0.2
            lensAlpha[Ember.lensRing + j] = lensAmt * lensAmt
        }

        // ---- can't hear: a red pixel line at each side (drawn out from the middle), gently pulsing
        if mutePts.count != 10 { mutePts = Array(repeating: center, count: 10); muteAlpha = Array(repeating: 0, count: 10) }
        let muteVis = muteAmt * (1 - talkAmt)
        for (si, side) in ([-1.0, 1.0] as [CGFloat]).enumerated() {
            for j in 0..<5 {
                let rr = CGFloat(j - 2)
                mutePts[si * 5 + j] = center + pose.off + CGPoint(x: side * 19.5, y: rr * 3.2 * (0.25 + 0.75 * muteAmt))
                muteAlpha[si * 5 + j] = muteVis * (0.78 + 0.22 * sin(t * 2.4)) * (abs(rr) == 2 ? 0.75 : 1)
            }
        }

        // ---- connecting: a little comet circling the orb
        let on = Ember.orbitCount
        if orbitPts.count != on { orbitPts = Array(repeating: center, count: on); orbitBright = Array(repeating: 0, count: on); orbitAlpha = Array(repeating: 0, count: on) }
        for k in 0..<on {
            let a = t * 4.2 - CGFloat(k) * 0.24
            orbitPts[k] = center + pose.off + CGPoint(x: cos(a) * 21, y: sin(a) * 21)
            orbitBright[k] = 0.7 - CGFloat(k) * 0.12
            orbitAlpha[k] = connectAmt * (1 - CGFloat(k) / CGFloat(on))
        }

        // ---- listening ring: a circle that swells and ripples with the user's voice
        let rn = Ember.ringCount
        if ringPts.count != rn { ringPts = Array(repeating: center, count: rn); ringBright = Array(repeating: 0, count: rn); ringAlpha = Array(repeating: 0, count: rn) }
        let lv = min(1, max(0, hearLvl - 0.22) / 0.5)
        for i in 0..<rn {
            let a = CGFloat(i) / CGFloat(rn) * 2 * .pi + t * 0.35
            let wob = 0.55 + 0.45 * sin(4 * a + t * 7.0) * cos(3 * a - t * 4.3)
            let r = 19 + 10 * lv * wob + 1.0 * sin(t * 2.6 + CGFloat(i))
            ringPts[i] = center + pose.off + CGPoint(x: cos(a) * r, y: sin(a) * r)
            ringAlpha[i] = listenAmt * (0.3 + 0.7 * lv) * (0.65 + 0.35 * wob)
            ringBright[i] = 0.15 + 0.7 * lv * wob
        }

        // ---- speaking bars: columns stream outwards from both sides, each a little behind the last
        let cols = Ember.waveCols, rows = Ember.waveRows
        let wn = 2 * cols * rows
        if wavePts.count != wn { wavePts = Array(repeating: center, count: wn); waveBright = Array(repeating: 0, count: wn); waveAlpha = Array(repeating: 0, count: wn) }
        var idx = 0
        for side in [-1.0, 1.0] as [CGFloat] {
            for k in 0..<cols {
                let lvK = (speech(at: now - Double(k) * 0.07) ?? 0) * talkAmt
                let h = lvK * (1 - 0.12 * CGFloat(k)) * 5.6     // lit pixels in this column
                let x = side * (19.5 + CGFloat(k) * 4.2)
                for j in 0..<rows {
                    let rr = CGFloat(j - rows / 2)
                    let lit = abs(rr) * 2 + 1 <= h.rounded() || (rr == 0 && lvK > 0.08)
                    wavePts[idx] = center + pose.off + CGPoint(x: x, y: rr * 4.2 * (lit ? 1 : 0.4))
                    waveAlpha[idx] = lit ? talkAmt * (1 - 0.14 * CGFloat(k)) : 0
                    waveBright[idx] = 0.2 + 0.6 * lvK
                    idx += 1
                }
            }
        }

        // ---- asleep: little pixel z's rising one after another from above the shoulder
        let zN = 3, zC = Ember.zGlyph.count
        if zzzPts.count != zN * zC {
            zzzPts = Array(repeating: center, count: zN * zC)
            zzzBright = Array(repeating: 0, count: zN * zC)
            zzzAlpha = Array(repeating: 0, count: zN * zC)
        }
        for k in 0..<zN {
            let p = (t * 0.22 + CGFloat(k) / CGFloat(zN)).truncatingRemainder(dividingBy: 1)
            let cell = 1.15 + 1.25 * p
            let ox = center.x + 9 + p * 13 + CGFloat(k % 2) * 2.4
            let oy = center.y - 8 - p * 26 - CGFloat(k) * 1.6
            let a = asleep ? sin(.pi * p) * 0.85 : 0
            for (j, g) in Ember.zGlyph.enumerated() {
                let i = k * zC + j
                zzzPts[i] = CGPoint(x: ox + g.x * cell, y: oy + g.y * cell)
                zzzBright[i] = 0.5 + 0.25 * sin(t * 1.7 + CGFloat(k))
                zzzAlpha[i] = a * (0.7 + 0.3 * sin(t * 2.3 + CGFloat(j)))
            }
        }

        // ---- idle acts: the props and their little effects
        actProps(now: now, pose: pose)

        // ---- frame pacing: full rate only while something is actually moving (an act alone runs at 30 fps, see Stage)
        let lively = emote != nil || now - blinkStart < 0.25 || talkAmt > 0.01 || listenAmt > 0.01 || now - gazeChangedAt < 0.4
            || hovered || hoverAmt > 0.01 || lensAmt > 0.01 || connectAmt > 0.01 || muteAmt > 0.01
            || [.thinking, .working, .confirm, .attentive].contains(mode)
        self.lively = lively
        for k in Ember.keys { dust.formations[k]?.slow = !lively }
    }

    // MARK: Idle acts (docs/02 §5.7)

    /// Play one act now (设置 › 待机小动作 › 试一下, `show.act`). It still stops as soon as something needs the orb.
    func perform(_ a: Act, seconds: Double) {
        sleepy = false; asleep = false
        startAct(a, now: CACurrentMediaTime(), until: CACurrentMediaTime() + max(3, seconds), preview: true)
    }

    /// Play a plugin's idle act now (试一下 / `show.act` with its plugin:<id>:<act> id): its base act, length, tint.
    func perform(_ e: PluginActs.Entry, seconds: Double? = nil) {
        sleepy = false; asleep = false
        let now = CACurrentMediaTime()
        startAct(e.base, now: now, until: now + max(3, seconds ?? e.duration ?? max(6, Prefs.idleActLength)), preview: true, plugin: e)
    }

    private func startAct(_ a: Act, now: CFTimeInterval, until: CFTimeInterval, preview: Bool, plugin: PluginActs.Entry? = nil) {
        act = a; actStart = now; actUntil = until; actPreview = preview
        actTint = plugin?.hue; actPlugin = plugin?.id
        if let p = plugin { lastPluginAct = p.id } else { lastAct = a; lastPluginAct = nil }
        Stage.shared.wake()
    }

    private func endAct(_ now: CFTimeInterval) {
        act = nil
        actTint = nil; actPlugin = nil
        actPreview = false
        sleepyHoldUntil = now + 6   // a few awake seconds before it dozes off again
        nextActAt = now + Prefs.idleActEvery * Double.random(in: 0.6...1.4)
    }

    /// The orb sits right under the notch: anything drawn above it would vanish behind the notch, so the "sky" of an
    /// act (rising notes, juggled balls, stars) is mirrored below it there.
    private var cramped: Bool {
        guard let s = Geo.screen(containing: center) else { return true }
        return center.y - Geo.toCG(s.frame).minY < 90
    }

    private static func hash(_ n: CGFloat) -> CGFloat {
        let v = sin(n * 12.9898) * 43758.5453
        return v - floor(v)
    }

    private static func stretchCurve(_ u: CGFloat) -> (s: CGFloat, shiver: CGFloat) {
        let c = u.truncatingRemainder(dividingBy: 4.2)
        func ease(_ x: CGFloat) -> CGFloat { let t = min(max(x, 0), 1); return t * t * (3 - 2 * t) }
        if c < 1.5 { return (ease(c / 1.5), 0) }
        if c < 2.3 { return (1, 0) }
        if c < 3.0 { return (1 - ease((c - 2.3) / 0.7), 0) }
        return (0, 0.06 * sin(u * 38) * (1 - (c - 3) / 1.2))
    }

    /// The body, face and gaze of an act.
    private func actPose(_ a: Act, u: CGFloat, pose: inout Pose, eye: inout Eye, gaze: inout CGPoint) {
        let up: CGFloat = cramped ? 1 : -1   // where its "sky" is
        switch a {
        case .music:
            let ph = u * 1.85
            pose.off.y += 0.9 - 1.6 * abs(sin(.pi * ph))
            pose.rot += 0.07 * sin(.pi * ph)
            eye = .happy; gaze = .zero
        case .sing:
            pose.rot += 0.06 * sin(2 * .pi * 0.55 * u)
            pose.off.y += 0.5 * sin(2 * .pi * 1.1 * u)
            eye = .happy; gaze = CGPoint(x: 0, y: up)
        case .read:
            pose.off.y += 0.5
            let lp = (u / 2.4).truncatingRemainder(dividingBy: 1)
            gaze = CGPoint(x: lp < 0.2 ? -1 : (lp < 0.6 ? 0 : 1), y: 1)
            eye = .open
        case .game:
            eye = .dot
            let r = Ember.hash(floor(u * 2.2) + 3)
            gaze = CGPoint(x: r < 0.33 ? -1 : (r < 0.66 ? 0 : 1), y: 1)
            if (u * 2.6).truncatingRemainder(dividingBy: 1) < 0.18 { pose.off.y += 0.6; pose.sy -= 0.03 }
            pose.rot += 0.03 * sin(u * 9)
        case .juggle:
            eye = .wide
            let c = cos(2 * .pi * u * 0.85)
            gaze = CGPoint(x: c > 0.35 ? 1 : (c < -0.35 ? -1 : 0), y: up)
            pose.off.y += 0.5 * sin(4 * .pi * u * 0.85)
        case .bubble:
            let c = u.truncatingRemainder(dividingBy: 3.4)
            if c < 1.5 { eye = .open; gaze = CGPoint(x: 1, y: 0); pose.sx += 0.04 * c / 1.5; pose.sy -= 0.02 * c / 1.5 }
            else { eye = c < 2.7 ? .open : .wide; gaze = CGPoint(x: 1, y: cramped ? 0 : -1) }
        case .coffee:
            let c = u.truncatingRemainder(dividingBy: 5)
            if c > 3.8 { let k = sin(.pi * (c - 3.8) / 1.2); pose.rot += 0.12 * k; pose.off.x += 1.2 * k; eye = .happy }
            else { eye = .open; gaze = CGPoint(x: 1, y: 1) }
        case .stars:
            pose.off.y += up * -0.4
            eye = .open
            gaze = CGPoint(x: sin(u * 0.45) > 0 ? 1 : -1, y: up)
        case .yoyo:
            let drop = abs(sin(.pi * u / 1.3))
            gaze = CGPoint(x: 1, y: drop > 0.45 ? 1 : 0)
            eye = .open
            pose.off.y -= 0.6 * (1 - drop)
        case .stretch:
            let (k, shiver) = Ember.stretchCurve(u)
            pose.sy += 0.16 * k; pose.sx -= 0.08 * k; pose.off.y -= 2.2 * k
            pose.rot += shiver
            eye = k > 0.3 ? .closed : .happy; gaze = .zero
        }
    }

    /// Props in body cells (they follow the pose) and effects in free cells around the orb (3 pt each).
    private func actProps(now: CFTimeInterval, pose: Pose) {
        var pp: [CGPoint] = [], pb: [CGFloat] = [], pa: [CGFloat] = []
        var fp: [CGPoint] = [], fb: [CGFloat] = [], fa: [CGFloat] = []
        let base = center + pose.off
        defer {
            while pp.count < Ember.propN { pp.append(base); pb.append(0); pa.append(0) }
            while fp.count < Ember.fxN { fp.append(base); fb.append(0); fa.append(0) }
            propPts = Array(pp.prefix(Ember.propN)); propBright = Array(pb.prefix(Ember.propN)); propAlpha = Array(pa.prefix(Ember.propN))
            fxPts = Array(fp.prefix(Ember.fxN)); fxBright = Array(fb.prefix(Ember.fxN)); fxAlpha = Array(fa.prefix(Ember.fxN))
        }
        guard let a = act else { return }
        let u = CGFloat(now - actStart)
        let fade = max(0, min(1, u / 0.45) * (actUntil.isFinite ? min(1, CGFloat(actUntil - now) / 0.45) : 1))
        let up: CGFloat = cramped ? 1 : -1   // y direction of the act's "sky"
        func body(_ x: CGFloat, _ y: CGFloat) -> CGPoint { place(CGPoint(x: x, y: y), pose) }
        func free(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: base.x + x * Ember.cell, y: base.y + y * Ember.cell) }
        func P(_ p: CGPoint, _ b: CGFloat = 0.25, _ al: CGFloat = 1) { pp.append(p); pb.append(b); pa.append(max(0, al) * fade) }
        func F(_ p: CGPoint, _ b: CGFloat = 0.3, _ al: CGFloat = 1) { fp.append(p); fb.append(b); fa.append(max(0, al) * fade) }
        func note(_ x: CGFloat, _ y: CGFloat, _ al: CGFloat) {
            for g in Ember.noteGlyph { F(free(x + (g.x - 1.5) * 0.8, y + (g.y - 2) * 0.8), 0.45, al) }
        }

        switch a {
        case .music:
            propHue = Hue.orchid; fxHue = Hue.ember
            for i in 0..<10 {   // the headband over the top
                let th = -CGFloat.pi + 0.38 + (CGFloat.pi - 0.76) * CGFloat(i) / 9
                P(body(cos(th) * 5.3, sin(th) * 5.3), 0.3)
            }
            for side in [-1.0, 1.0] as [CGFloat] {   // the ear cups
                for col in 0..<2 { for row in 0..<3 { P(body(side * (4.9 + CGFloat(col) * 0.85), -0.9 + CGFloat(row) * 0.9), 0.5) } }
            }
            for k in 0..<3 {   // notes drifting off the sides
                let ph = (u / 2.4 + CGFloat(k) / 3).truncatingRemainder(dividingBy: 1)
                let side: CGFloat = k % 2 == 0 ? 1 : -1
                note(side * (6.4 + ph * 3.5) + sin(ph * 6 + CGFloat(k)) * 0.5, up * (0.5 + ph * 7), sin(.pi * ph))
            }
        case .sing:
            propHue = Hue.ember; fxHue = Hue.ember
            for k in 0..<3 {
                let ph = (u / 2.2 + CGFloat(k) / 3).truncatingRemainder(dividingBy: 1)
                if cramped {   // under the notch: the notes float out to the sides
                    let side: CGFloat = k % 2 == 0 ? 1 : -1
                    note(side * (5.6 + ph * 4.5), 1 + ph * 3 + sin(ph * 5) * 0.6, sin(.pi * ph))
                } else {
                    note((CGFloat(k) - 1) * 2.6 + sin(ph * 5 + CGFloat(k)) * 0.8, -5.4 - ph * 6.5, sin(.pi * ph))
                }
            }
        case .read:
            propHue = Hue.ember; fxHue = Hue.ember
            func top(_ x: CGFloat) -> CGFloat { 5.6 - 0.14 * abs(x) }
            var x: CGFloat = -5.2
            while x <= 5.21 { P(body(x, top(x)), 0.35); P(body(x, top(x) + 2.4), 0.2); x += 0.866 }   // the open book
            for side in [-1.0, 1.0] as [CGFloat] { for k in 1...2 { P(body(side * 5.2, top(5.2) + CGFloat(k) * 0.8), 0.2) } }
            for k in 0..<3 { P(body(0, 5.9 + CGFloat(k) * 0.75), 0.5) }   // spine
            for side in [-1.0, 1.0] as [CGFloat] {   // lines of text
                for line in 0..<2 {
                    var tx: CGFloat = 1.0
                    while tx <= 4.21 { P(body(side * tx, top(tx) + 0.85 + CGFloat(line) * 0.75), -0.25, 0.45); tx += 0.8 }
                }
            }
            let fpg = (u / 7).truncatingRemainder(dividingBy: 1)   // now and then a page turns
            if fpg > 0.88 {
                let f = (fpg - 0.88) / 0.12
                for k in 0..<3 { F(body(4.6 - 9.2 * f, 5.6 + CGFloat(k) * 0.8 - 0.6 * sin(.pi * f)), 0.6) }
            }
        case .game:
            propHue = Hue.tide; fxHue = Hue.orchid
            var x: CGFloat = -5.4
            while x <= 5.41 { P(body(x, 5.2), 0.3); P(body(x, 8.6), 0.3); x += 0.9 }   // the console
            for k in 1...3 { let y = 5.2 + CGFloat(k) * 0.85; P(body(-5.6, y), 0.3); P(body(5.6, y), 0.3) }
            let frame = floor(u * 6.5)
            for i in 0..<5 {   // its flickering screen
                for j in 0..<3 {
                    let h = Ember.hash(frame * 31 + CGFloat(i * 7 + j))
                    P(body(-1.8 + CGFloat(i) * 0.9, 5.95 + CGFloat(j) * 0.85), -0.2 + 0.9 * h, 0.35 + 0.65 * h)
                }
            }
            for d in Ember.cross { P(body(-3.7 + d.x * 0.8, 6.9 + d.y * 0.8), 0.4) }   // d-pad
            let press = (u * 2.6).truncatingRemainder(dividingBy: 1) < 0.18
            P(body(3.3, 6.5), press ? 0.9 : 0.3); P(body(4.2, 7.3), press ? 0.3 : 0.6)
            for k in 0..<2 {   // little sparkles beside it
                let q = u / 1.3 + CGFloat(k) * 0.5
                let slot = floor(q), ph = q - slot
                let side: CGFloat = Ember.hash(slot * 7 + CGFloat(k)) < 0.5 ? -1 : 1
                let sx = side * (6.5 + 2 * Ember.hash(slot * 11 + 2)), sy = -3 + 4 * Ember.hash(slot * 13 + 1)
                let al = ph < 0.5 ? sin(.pi * ph * 2) : 0
                for d in Ember.cross { F(free(sx + d.x * 0.85, sy + d.y * 0.85), d == .zero ? 0.8 : 0.3, al) }
            }
        case .juggle:
            propHue = Hue.orchid; fxHue = Hue.orchid
            for k in 0..<3 {
                let th = 2 * .pi * (u * 0.85 + CGFloat(k) / 3)
                let bx = 3.6 * cos(th), by = up * (8.2 + 2.3 * sin(th))
                for d in [CGPoint(x: 0, y: 0), CGPoint(x: 0.6, y: 0), CGPoint(x: 0, y: 0.6), CGPoint(x: 0.6, y: 0.6)] {
                    P(free(bx - 0.3 + d.x, by - 0.3 + d.y), 0.45)
                }
            }
        case .bubble:
            propHue = Hue.tide; fxHue = Hue.tide
            let c = u.truncatingRemainder(dividingBy: 3.4)
            let dir = cramped ? CGPoint(x: 1, y: 0) : CGPoint(x: 0.15, y: -1)
            var bx: CGFloat = 5.2, by: CGFloat = 0.8, r: CGFloat = 2.4
            if c < 1.5 { r = 0.4 + 2 * c / 1.5; bx = 5.2 + r }
            else {
                let f = min(1, (c - 1.5) / 1.2)
                bx = 7.6 + dir.x * f * 6 + sin(f * 6) * 0.5; by = 0.8 + dir.y * f * 6.5
            }
            if c < 2.7 {
                for k in 0..<14 {
                    let th = 2 * .pi * CGFloat(k) / 14
                    F(free(bx + cos(th) * r, by + sin(th) * r), k == 3 ? 0.9 : 0.2, k == 3 ? 1 : 0.75)
                }
            } else {   // pop
                let f = (c - 2.7) / 0.7
                for k in 0..<8 {
                    let th = 2 * .pi * CGFloat(k) / 8
                    F(free(bx + cos(th) * (r + f * 3), by + sin(th) * (r + f * 3)), 0.7, 1 - f)
                }
            }
        case .coffee:
            propHue = Hue.ember; fxHue = Hue.ion
            for k in 0..<4 { let y = 1.6 + CGFloat(k) * 0.9; P(body(5.0, y), 0.3); P(body(7.6, y), 0.3) }   // the mug
            for k in 1..<3 { P(body(5.0 + CGFloat(k) * 0.87, 4.3), 0.3) }
            for h in [CGPoint(x: 8.3, y: 2.1), CGPoint(x: 8.9, y: 2.7), CGPoint(x: 8.9, y: 3.4), CGPoint(x: 8.3, y: 4.0)] { P(body(h.x, h.y), 0.3) }
            for k in 0..<3 { P(body(5.65 + CGFloat(k) * 0.65, 1.9), 0.7) }   // coffee
            for k in 0..<3 {   // steam
                let ph = (u / 2 + CGFloat(k) / 3).truncatingRemainder(dividingBy: 1)
                for j in 0..<3 {
                    let yy = 1.0 - ph * 4.5 - CGFloat(j) * 0.6
                    let xx = 5.7 + CGFloat(k) * 0.85 + sin(ph * 7 + CGFloat(j) * 0.8 + CGFloat(k)) * 0.45
                    F(body(xx, yy), 0.6, 0.75 * sin(.pi * ph) * (1 - CGFloat(j) * 0.25))
                }
            }
        case .stars:
            propHue = Hue.ember; fxHue = Hue.tide
            let angles: [CGFloat] = [-2.75, -2.35, -1.95, -1.57, -1.2, -0.8, -0.4]
            for (k, th) in angles.enumerated() {
                let r: CGFloat = k % 2 == 0 ? 9 : 11
                let sx = cos(th) * r, sy = (sin(th) * r + 1) * -up
                let tw = 0.5 + 0.5 * sin(u * 2.3 + CGFloat(k) * 1.7)
                P(free(sx, sy), 0.6 * tw, 0.35 + 0.65 * tw)
                for d in Ember.cross.dropFirst() { P(free(sx + d.x * 0.85, sy + d.y * 0.85), 0.15, 0.8 * tw * tw) }
            }
            let sp = (u / 5.5).truncatingRemainder(dividingBy: 1)   // a shooting star now and then
            if sp < 0.17 {
                let f = sp / 0.17
                let hx = -9 + 15 * f, hy = (-11 + 6 * f) * -up
                for j in 0..<6 {
                    F(free(hx - CGFloat(j) * 0.75, hy - CGFloat(j) * 0.3 * -up), 0.7 - CGFloat(j) * 0.1, (1 - CGFloat(j) / 6) * sin(.pi * f))
                }
            }
        case .yoyo:
            propHue = Hue.orchid; fxHue = Hue.orchid
            let drop = abs(sin(.pi * u / 1.3))
            let d = 1.5 + 6.5 * drop
            let start = CGPoint(x: 1.8, y: 4.2)
            for k in 0..<8 { let f = CGFloat(k + 1) / 9; P(body(start.x, start.y + d * f), -0.1, 0.6) }   // the string
            let cy = start.y + d + 1
            for dd in Ember.cross { P(body(start.x + dd.x * 0.75, cy + dd.y * 0.75), 0.45) }
            for dd in [CGPoint(x: 0.75, y: 0.75), CGPoint(x: -0.75, y: 0.75), CGPoint(x: 0.75, y: -0.75), CGPoint(x: -0.75, y: -0.75)] {
                P(body(start.x + dd.x, cy + dd.y), 0.25)
            }
        case .stretch:
            propHue = Hue.ember; fxHue = Hue.ember
            let (k, _) = Ember.stretchCurve(u)
            if k > 0.85 {
                for (i, th) in ([-0.7, -2.45, -1.2, -1.95] as [CGFloat]).enumerated() {
                    let r: CGFloat = 6.6 + CGFloat(i % 2) * 0.8
                    let side: CGFloat = cos(th) > 0 ? 1 : -1
                    let sx = cramped ? side * (6.6 + CGFloat(i / 2) * 1.8) : cos(th) * r
                    let sy = cramped ? 0.5 + CGFloat(i / 2) * 1.6 : sin(th) * r - 2
                    for d in Ember.cross { F(free(sx + d.x * 0.85, sy + d.y * 0.85), d == .zero ? 0.8 : 0.3, (k - 0.85) / 0.15) }
                }
            }
        }
        if let t = actTint { propHue = t }   // a plugin act's own prop colour (its effects keep the act's hue)
    }

    // MARK: Helpers

    private func touch(_ now: CFTimeInterval = CACurrentMediaTime()) {
        lastActive = now
        if sleepy { sleepy = false; asleep = false; play(.surprise) }
    }

    private func place(_ c: CGPoint, _ p: Pose) -> CGPoint {
        let x = c.x * Ember.cell * p.sx, y = c.y * Ember.cell * p.sy
        let cr = cos(p.rot), sr = sin(p.rot)
        return CGPoint(x: center.x + p.off.x + x * cr - y * sr, y: center.y + p.off.y + x * sr + y * cr)
    }

    /// 0…1 speech level at time t: Genie's real audio envelope when it has one, else a syllable-like stand-in
    /// while text is being said; nil when silent.
    private func speech(at t: CFTimeInterval) -> CGFloat? {
        if let v = VoiceIO.shared.outputLevel(at: t) { return CGFloat(v) }
        for w in talkWindows where t >= w.start && t < w.end {
            let x = CGFloat(t - w.start), left = CGFloat(w.end - t)
            let ramp = min(1, x / 0.1, left / 0.15)
            let syl = pow(abs(sin(.pi * 4.4 * x + w.seed)), 1.4)
            return ramp * (0.2 + 0.8 * syl * (0.7 + 0.3 * sin(x * 1.9 + w.seed * 3)))
        }
        return nil
    }

    private func emoteGlow(_ now: CFTimeInterval) -> CGFloat {
        guard let em = emote, em == .hello || em == .happy || em == .surprise else { return 0 }
        let s = CGFloat(now - emoteStart)
        return 0.35 * max(0, 1 - s / 0.6)
    }

    private static func duration(_ e: Emote) -> CGFloat {
        switch e {
        case .hello: return 1.2
        case .happy: return 1.5
        case .nod: return 0.6
        case .shake: return 1.6
        case .oops: return 0.8
        case .surprise: return 0.7
        case .wiggle: return 0.9
        case .look: return 2.4
        }
    }

    private func apply(_ e: Emote, _ s: CGFloat, _ pose: inout Pose, _ eye: inout Eye, _ g: inout CGPoint) {
        switch e {
        case .hello, .happy:
            let height: CGFloat = e == .hello ? 8 : 6
            if s < 0.42 { pose.off.y -= height * sin(.pi * s / 0.42) }
            else if s < 0.62 { let k = sin(.pi * (s - 0.42) / 0.2); pose.sx *= 1 + 0.14 * k; pose.sy *= 1 - 0.16 * k }
            if s > 0.05 && s < Ember.duration(e) - 0.1 { eye = .happy }
        case .nod:
            pose.off.y += 2.4 * max(0, sin(s / 0.6 * 4 * .pi))
            g.y = 1
        case .shake:
            if s < 0.75 { pose.off.x += 3.2 * sin(s / 0.75 * 6 * .pi) * (1 - s / 0.75) }
            eye = .sad
        case .oops:
            let k = s < 0.18 ? s / 0.18 : max(0, 1 - (s - 0.18) / 0.5)
            pose.sx *= 1 + 0.16 * k; pose.sy *= 1 - 0.2 * k
            if s < 0.65 { eye = .tight }
        case .surprise:
            let k = s < 0.1 ? s / 0.1 : max(0, 1 - (s - 0.1) / 0.5)
            pose.sx *= 1 + 0.12 * k; pose.sy *= 1 + 0.12 * k; pose.off.y -= 2.5 * k
            eye = .wide
        case .wiggle:
            pose.rot += 0.16 * sin(s / 0.9 * 4 * .pi) * (1 - s / 0.9)
        case .look:
            g = CGPoint(x: s < 1.0 ? -1 : (s < 2.0 ? 1 : 0), y: 0)
        }
    }

    /// Both eyes in body cells, before gaze (up to `eyeCount` cells; shorter lists repeat their last cell).
    private static func eyeLayout(_ e: Eye, _ t: CGFloat) -> [CGPoint] {
        switch e {
        case .x:
            let l = [CGPoint(x: -3, y: -1), CGPoint(x: -1, y: -1), CGPoint(x: -2, y: 0), CGPoint(x: -3, y: 1), CGPoint(x: -1, y: 1)]
            return l + l.map { CGPoint(x: -$0.x, y: $0.y) }
        case .dots:   // "···", each dot hopping up in turn
            return (0..<3).map { k in
                var ph = (t * 1.6 - CGFloat(k) * 0.22).truncatingRemainder(dividingBy: 1)
                if ph < 0 { ph += 1 }
                return CGPoint(x: CGFloat(k - 1) * 2, y: ph < 0.22 ? -1 : 0)
            }
        case .detective:   // left eye squints, right eye is a big pupil under the lens
            return [CGPoint(x: -3, y: 0), CGPoint(x: -2, y: 0), CGPoint(x: -1, y: 0),
                    CGPoint(x: 2, y: -1), CGPoint(x: 3, y: -1), CGPoint(x: 2, y: 0), CGPoint(x: 3, y: 0)]
        default:
            let c = eyeCells(e)
            return c.map { CGPoint(x: -2 + $0.x, y: $0.y) } + c.map { CGPoint(x: 2 - $0.x, y: $0.y) }
        }
    }

    /// Cells of the left eye, relative to its anchor (column −2, row 0 of the disc). The right eye mirrors x.
    private static func eyeCells(_ e: Eye) -> [CGPoint] {
        switch e {
        case .open: return [CGPoint(x: 0, y: -1), CGPoint(x: 0, y: 0)]
        case .wide: return [CGPoint(x: 0, y: -2), CGPoint(x: 0, y: -1), CGPoint(x: 0, y: 0)]
        case .closed: return [CGPoint(x: -1, y: 0), CGPoint(x: 0, y: 0), CGPoint(x: 1, y: 0)]
        case .happy: return [CGPoint(x: -1, y: 0), CGPoint(x: 0, y: -1), CGPoint(x: 1, y: 0)]
        case .sad: return [CGPoint(x: -1, y: 0), CGPoint(x: 0, y: 0), CGPoint(x: 1, y: -1)]
        case .tight: return [CGPoint(x: -1, y: -1), CGPoint(x: 0, y: 0), CGPoint(x: -1, y: 1)]
        case .dot, .x, .dots, .detective: return [CGPoint(x: 0, y: 0)]
        }
    }
}
