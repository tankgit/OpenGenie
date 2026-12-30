import AppKit

/// Glue between the mic, the screen and the core while the duplex front is live: every 1 s unit goes up
/// with the latest screen frame; input level drives the aura; model speech is queued and mirrored in the mist.
final class VoiceSession {
    static let shared = VoiceSession()
    private(set) var framesOn = false
    private(set) var skydive = false
    private var fragmentIndex = 0
    private(set) var pointingOn = false
    private var lastCancel = 0
    private var awaitingFirstUnit = false
    private var maxDim: CGFloat = 1280
    private var quality: CGFloat = 0.6
    private var latestFrame: String?
    private var frameTimer: Timer?
    private var capturing = false
    private var lastVoiceAt: CFTimeInterval = 0
    private var lobeTimer: Timer?
    private var speakingTimer: Timer?
    var active: Bool { VoiceIO.shared.running }

    func start(_ p: [String: Any], reply: @escaping Router.Reply) {
        framesOn = (p.bool("frames") ?? true) && Capture.permitted
        maxDim = CGFloat(p.num("max_dim") ?? 1280)
        quality = CGFloat(p.num("quality") ?? 0.6)
        let io = VoiceIO.shared
        skydive = p.bool("skydive") == true
        pointingOn = p.bool("pointing") == true
        lastCancel = Pointing.shared.cancelRevision
        fragmentIndex = 0
        awaitingFirstUnit = true
        io.useFragments(skydive)
        io.onUnit = { [weak self] data, levels in self?.unit(data, levels) }
        io.onLevel = { [weak self] l in self?.level(l) }
        io.start { [weak self] r in
            guard let self else { return }
            switch r {
            case .success(var info):
                if self.framesOn { self.startFrames() }
                info["frames"] = self.framesOn
                Mist.shared.tts = false   // the duplex model speaks now; no system TTS
                Stage.shared.setMode(.ambient)
                reply(.success(info))
            case .failure(let e): reply(.failure(e))
            }
        }
    }

    func stop() {
        VoiceIO.shared.stop()
        frameTimer?.invalidate(); frameTimer = nil
        latestFrame = nil
        framesOn = false
        pointingOn = false
        Stage.shared.aura.removeLobe("voice")
    }

    // MARK: Units & frames

    private func unit(_ data: Data, _ levels: [Float]) {
        if awaitingFirstUnit && VoiceIO.shared.listening {
            awaitingFirstUnit = false
            Log.info("voice: first mic packet (\(data.count / 4) samples, \(levels.count) levels)")
        }
        var d: [String: Any] = ["audio": data.base64EncodedString(), "levels": levels.map { Double($0) }]
        if skydive && data.count == 16000 {
            d["fragment"] = true
            fragmentIndex = (fragmentIndex + 1) % 4
        }
        if framesOn, fragmentIndex == 0, let f = latestFrame { d["frame"] = f }
        // Sample the frames already drawn by Pointing on the main thread. No AX queries or RPC
        // round-trip on the speech path. Core aligns the snapshot with the user's voiced frames.
        if pointingOn {
            let pointing = Pointing.shared
            let refs = pointing.voiceReferents()
            if Prefs.eyes && VoiceIO.shared.listening && (refs.isEmpty || !Router.screenLocked) {
                if !refs.isEmpty { d["pointing"] = refs.prefix(32).map { $0.voiceJSON } }
                if lastCancel != pointing.cancelRevision { d["pointing_clear"] = true }
            } else { d["pointing_clear"] = true }
            lastCancel = pointing.cancelRevision
        }
        Bridge.shared.emit("sense.unit", d)
    }

    private func startFrames() {
        frameTimer?.invalidate()
        grab()
        frameTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in self?.grab() }
    }

    /// The display under the pointer, Genie's own windows excluded.
    private func grab() {
        let size = CGSize(width: maxDim, height: (maxDim * 10 / 16).rounded())   // fixed 16:10 for the whole session
        // eyes closed in settings: keep the session's frame size, but show it nothing
        if !Prefs.eyes { latestFrame = VoiceSession.blank(size); return }
        guard !capturing, let screen = Geo.screen(containing: Geo.mouse()) else { return }
        capturing = true
        let rect = Geo.toCG(screen.frame), q = quality
        Task.detached { [weak self] in
            let shot = try? await Capture.region(rect, quality: q, fixed: size)
            await MainActor.run {
                if let s = shot { self?.latestFrame = s.jpeg.base64EncodedString() }
                self?.capturing = false
            }
        }
    }

    private static var blankCache: (CGSize, String)?
    /// A black JPEG of the session's frame size (what the front "sees" with its eyes closed).
    static func blank(_ size: CGSize) -> String? {
        if let c = blankCache, c.0 == size { return c.1 }
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width), pixelsHigh: Int(size.height), bitsPerSample: 8,
                                         samplesPerPixel: 3, hasAlpha: false, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)
        else { return nil }
        if let p = rep.bitmapData { memset(p, 0, rep.bytesPerRow * rep.pixelsHigh) }
        guard let jpg = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.5]) else { return nil }
        let b64 = jpg.base64EncodedString()
        blankCache = (size, b64)
        return b64
    }

    // MARK: Reflex: the user's voice rises from the bottom edge

    private func level(_ l: Float) {
        Stage.shared.ember.hear(l)
        SettingsWindow.shared.level(l)
        Stage.shared.wake()
        guard l > 0.18, let s = NSScreen.screens.first else { return }
        lastVoiceAt = CACurrentMediaTime()
        let f = Geo.toCG(s.frame)
        Stage.shared.aura.setLobe("voice", at: CGPoint(x: f.midX, y: f.maxY), strength: CGFloat(0.12 + 0.5 * l), radius: 300)
        Stage.shared.wake()
        if lobeTimer == nil {
            lobeTimer = Timer.scheduledTimer(withTimeInterval: 0.15, repeats: true) { [weak self] t in
                guard let self else { return }
                if CACurrentMediaTime() - self.lastVoiceAt > 0.35 {
                    Stage.shared.aura.removeLobe("voice"); Stage.shared.wake()
                    t.invalidate(); self.lobeTimer = nil
                }
            }
        }
    }

    // MARK: Speech out

    func play(_ p: [String: Any]) -> [String: Any] {
        guard !skydive || p.bool("approved") == true else { return ["ok": false] }
        guard let b64 = p.str("audio"), let pcm = Data(base64Encoded: b64) else { return ["ok": false] }
        let (delay, dur) = VoiceIO.shared.play(pcm)
        if let text = p.str("text"), !text.isEmpty { Mist.shared.stream(text, delay: delay, duration: max(dur, 0.3)) }
        speaking(until: VoiceIO.shared.queuedSeconds)
        return ["delay": delay, "duration": dur, "queued": VoiceIO.shared.queuedSeconds]
    }

    func text(_ text: String) {
        Mist.shared.stream(text, delay: VoiceIO.shared.queuedSeconds, duration: max(0.4, Double(text.count) * 0.18))
    }

    func turnEnd() { Mist.shared.streamEnd(after: VoiceIO.shared.queuedSeconds) }

    func flush() {
        VoiceIO.shared.flush()
        Stage.shared.ember.quiet()
        Mist.shared.streamEnd(after: 0)
        speaking(until: 0)
    }

    private func speaking(until seconds: Double) {
        speakingTimer?.invalidate()
        if seconds > 0.05 {
            Stage.shared.aura.speaking = true
            if Stage.shared.aura.mode == .ambient || Stage.shared.aura.mode == .attentive { Stage.shared.setMode(.engaged) }
            speakingTimer = Timer.scheduledTimer(withTimeInterval: seconds + 0.25, repeats: false) { _ in
                Stage.shared.aura.speaking = false
                if Stage.shared.aura.mode == .engaged { Stage.shared.setMode(.ambient) }
            }
        } else {
            Stage.shared.aura.speaking = false
            if Stage.shared.aura.mode == .engaged { Stage.shared.setMode(.ambient) }
        }
        Stage.shared.wake()
    }
}
