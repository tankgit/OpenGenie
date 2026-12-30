import AppKit
import AVFoundation
import AudioGuard

/// Ears and mouth for the duplex front (03 §4): echo-cancelled mic → 1 s units of 16 kHz float32,
/// plus a playback queue for the model's 24 kHz float32 speech. A WAV file can stand in for the mic
/// (`OPENGENIE_FAKE_MIC`) so the whole voice path can be tested without a microphone or permission.
final class VoiceIO {
    static let shared = VoiceIO()

    static let unitSamples = 16000
    private var packetSamples = VoiceIO.unitSamples
    func useFragments(_ enabled: Bool) {
        lock.lock(); defer { lock.unlock() }
        let n = enabled ? 4000 : VoiceIO.unitSamples
        if n != packetSamples {
            acc.removeAll(); levels.removeAll(); frameAcc.removeAll(); packetSamples = n
        }
    }
    private var engine = AVAudioEngine()
    // Setting the HAL unit's device on a duplex engine also redirects its playback.
    // Use a capture-only engine for pinned inputs and keep the player on the default output.
    private var capture: AVAudioEngine?
    private var inputDevice: VoiceInput?
    private var routeCheck: DispatchWorkItem?
    private var routeObserver: NSObjectProtocol?
    private var inputProblem = ""
    private var recoveryAttempts = 0
    private var failedDevice: VoiceInput?
    // Virtual microphones such as UU Remote cannot reliably use Voice Processing I/O (AEC).
    // Capture-only input also keeps a bad output route from taking down the microphone.
    // This is a baseline audio path, not a Skydive-only experiment.
    private static let safeRoute = true
    private var outputInterrupted = false

    private init() {
        VoiceInput.observe { [weak self] in self?.scheduleRouteCheck() }
        routeObserver = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange,
            object: nil, queue: nil) { [weak self] _ in
            // A retiring engine may post during deallocation. Even registering a weak reference
            // to the notification object can abort. Inspect only the current graph on main.
            DispatchQueue.main.async { [weak self] in self?.scheduleRouteCheck() }
        }
    }
    private let player = AVAudioPlayerNode()
    private let fmt16 = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
    private let fmt24 = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 24000, channels: 1, interleaved: false)!
    private var converter: AVAudioConverter?
    private var monoIn: AVAudioFormat?
    private let lock = NSLock()
    private var acc: [Float] = []
    private var levels: [Float] = []          // 50 ms RMS (dBFS) for the current unit
    private var frameAcc: [Float] = []
    private var fakeTimer: DispatchSourceTimer?
    private var fakeSamples: [Float] = []
    private var fakePos = 0
    private var playEnds: CFTimeInterval = 0  // when the queued speech finishes playing (host time)
    private var injected: [Float] = []        // synthetic speech mixed into the mic stream (tests / remote sessions)
    private var injectPos = 0
    private var duckUntil: CFTimeInterval = 0

    private(set) var running = false {
        didSet { if running != oldValue { SettingsWindow.shared.pushApp() } }
    }
    private(set) var usingFakeMic = false
    var muted = ProcessInfo.processInfo.environment["GENIE_MUTE"] == "1"
    /// The duplex session hears silence while this is on (the user is reading a passage for a new voice: VoiceRecorder).
    var holdUplink = false
    /// 听 is off: the mic is closed and the session gets silent units, so the duplex model keeps its own voice
    /// (answers, connector notifications) without hearing anything. Off ≠ stopped.
    private(set) var deaf = false
    /// Hearing the user right now (the 听 sense): a running session that is not deaf.
    var listening: Bool { running && !deaf && (usingFakeMic || ((capture ?? engine).isRunning && inputDevice != nil)) }

    var inputState: [String: Any] {
        let list = VoiceInput.available(), system = VoiceInput.systemID
        return ["uid": Prefs.voiceInputUID, "name": Prefs.voiceInputName,
                "system": list.first { $0.id == system }?.name ?? "",
                "devices": list.map { ["uid": $0.uid, "name": $0.name] },
                "active": listening ? (inputDevice?.name ?? "模拟音频") : "",
                "problem": running && !deaf ? inputProblem : ""]
    }

    func selectInput(_ uid: String) throws {
        let device = VoiceInput.available().first { $0.uid == uid }
        guard uid.isEmpty || device != nil else { throw HandsError.bad("设备已断开，请重新选择收音设备。") }
        Prefs.setVoiceInput(device)
        recoveryAttempts = 0
        if running && !deaf && !usingFakeMic { try restartAudio() }
    }

    private func scheduleRouteCheck() {
        routeCheck?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            defer { SettingsWindow.shared.pushApp() }
            guard self.running, !self.usingFakeMic else { return }
            let target = self.selectedDevice()
            let wrongInput = self.inputDevice?.id != target?.id || self.capture?.isRunning == false
            guard self.outputInterrupted || !self.engine.isRunning || (!self.deaf && wrongInput) else { return }
            if target != self.failedDevice { self.recoveryAttempts = 0 }
            guard self.recoveryAttempts < 3 else { return }
            do { try self.restartAudio() }
            catch { Log.warn("voice: route recovery failed: \(error)") }
        }
        routeCheck = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5, execute: work)
    }

    private func selectedDevice() -> VoiceInput? {
        let uid = Prefs.voiceInputUID, system = VoiceInput.systemID
        return VoiceInput.available().first { uid.isEmpty ? $0.id == system : $0.uid == uid }
    }

    private func restartAudio() throws {
        fakeTimer?.cancel(); fakeTimer = nil
        resetEngine()
        lock.lock(); acc.removeAll(); levels.removeAll(); frameAcc.removeAll(); lock.unlock()
        playEnds = CACurrentMediaTime(); outEnv.removeAll()
        if deaf { try startSilence(); try startOutputOnly() } else { try startEngine() }
    }

    /// One unit: 16 000 float32 samples (little-endian bytes) and twenty 50 ms levels in dBFS.
    var onUnit: ((Data, [Float]) -> Void)?
    /// ~20 Hz input level, 0…1, for the aura (reflex layer).
    var onLevel: ((Float) -> Void)?

    var isSpeaking: Bool { CACurrentMediaTime() < playEnds }
    /// Loudness of the queued speech in 20 ms steps (0…1), keyed by when each chunk plays; drives the ember's bars.
    private var outEnv: [(start: CFTimeInterval, values: [Float])] = []
    func outputLevel(at t: CFTimeInterval) -> Float? {
        for seg in outEnv where t >= seg.start {
            let i = Int((t - seg.start) / 0.02)
            if i < seg.values.count { return seg.values[i] }
        }
        return nil
    }
    /// Seconds of model speech still queued for playback.
    var queuedSeconds: Double { max(0, playEnds - CACurrentMediaTime()) }

    // MARK: Lifecycle

    func start(completion: @escaping (Result<[String: Any], HandsError>) -> Void) {
        if running { completion(.success(info())); return }
        if let path = ProcessInfo.processInfo.environment["OPENGENIE_FAKE_MIC"], !path.isEmpty {
            do {
                try startFake(path)
                try startOutputOnly()
                running = true
                completion(.success(info()))
            } catch { completion(.failure(HandsError(code: "audio_failed", message: "\(error)"))) }
            return
        }
        if deaf {   // no mic, no permission needed: silence goes up, the model's speech still plays
            do {
                try startSilence()
                try startOutputOnly()
                running = true
                completion(.success(info()))
            } catch { completion(.failure(HandsError(code: "audio_failed", message: "\(error)"))) }
            return
        }
        let begin = {
            do {
                try self.startEngine()
                self.running = true
                completion(.success(self.info()))
            } catch {
                completion(.failure(HandsError(code: "audio_failed", message: "\(error)")))
            }
        }
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            begin()
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                DispatchQueue.main.async {
                    if granted { begin() }
                    else { completion(.failure(HandsError(code: "no_permission", message: "Microphone permission denied"))) }
                }
            }
        default:
            completion(.failure(HandsError(code: "no_permission",
                message: "Microphone permission denied — enable OpenGenie in System Settings › Privacy & Security › Microphone")))
        }
    }

    func stop() {
        guard running else { return }
        running = false
        fakeTimer?.cancel(); fakeTimer = nil
        routeCheck?.cancel()
        resetEngine()
        lock.lock(); acc.removeAll(); levels.removeAll(); frameAcc.removeAll(); lock.unlock()
    }

    /// Turn the ears off or on without ending the session. Off: the mic (and its echo-cancelling engine) is released
    /// and silent units keep the duplex model's clock going, so it can still talk. On: the mic comes back.
    /// Switching rebuilds the audio engine, which drops any speech still queued.
    func setDeaf(_ on: Bool, completion: ((Bool) -> Void)? = nil) {
        guard on != deaf else { completion?(true); return }
        let resume = {
            self.deaf = on
            guard self.running, !self.usingFakeMic else { completion?(true); return }
            do {
                try self.restartAudio()
                Log.info("voice: \(on ? "ears off (silent units, speech still plays)" : "ears on")")
                completion?(true)
            } catch {
                Log.warn("voice: switching \(on ? "to deaf" : "to listening") failed: \(error)")
                completion?(false)
            }
        }
        // Back to listening needs the mic permission; going deaf never does.
        if !on && running && !usingFakeMic && AVCaptureDevice.authorizationStatus(for: .audio) != .authorized {
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                DispatchQueue.main.async { if granted { resume() } else { completion?(false) } }
            }
            return
        }
        resume()
    }

    private func info() -> [String: Any] {
        ["ok": true, "fake_mic": usingFakeMic, "deaf": deaf, "input_rate": 16000, "output_rate": 24000,
         "device": listening ? (inputDevice?.name ?? "") : ""]
    }

    private func startEngine() throws {
        let target = selectedDevice()
        if let target {
            // A loopback already contains the clean test signal. AEC can suppress the simultaneous monitor audio.
            if Prefs.voiceInputUID.isEmpty && !target.name.hasPrefix("BlackHole ") && !(Self.safeRoute && target.isVirtual) {
                do { try startEngine(device: target, voiceProcessing: true); return }
                catch {
                    Log.warn("voice: AEC unavailable (\(error)), retrying the same input without AEC")
                    resetEngine()
                }
            }
            do { try startEngine(device: target, voiceProcessing: false); return }
            catch {
                Log.warn("voice: cannot start selected input: \(error)")
                resetEngine()
            }
        }
        // Do not fall back to a real microphone when a pinned device disappears.
        inputProblem = target == nil ? "收音设备已断开，重新连接后会自动恢复。" : "收音设备启动失败，请重新选择设备。"
        try startSilence()
        try startOutputOnly()
        failedDevice = target
        if target != nil && recoveryAttempts < 3 { recoveryAttempts += 1; scheduleRouteCheck() }
    }

    private func resetEngine() {
        player.stop()
        if inputDevice != nil { (capture ?? engine).inputNode.removeTap(onBus: 0) }
        capture?.stop()
        capture = nil
        engine.stop()
        if player.engine != nil { engine.detach(player) }
        inputDevice = nil
        outputInterrupted = false
        engine = AVAudioEngine()
    }

    private func startEngine(device: VoiceInput, voiceProcessing: Bool) throws {
        let mic = voiceProcessing ? engine : AVAudioEngine()
        let input = mic.inputNode
        // Order matters (found by `--aec-test`): with voice processing the mixer→output path must exist
        // before any player is attached, otherwise the VPIO output unit fails to initialize (-10875).
        if voiceProcessing {
            _ = engine.outputNode
            _ = engine.mainMixerNode
            try input.setVoiceProcessingEnabled(true)   // echo cancellation: Genie must not hear itself
            input.voiceProcessingOtherAudioDuckingConfiguration =
                AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
            engine.connect(engine.mainMixerNode, to: engine.outputNode, format: nil)
        } else {
            capture = mic
            if !Self.safeRoute || input.auAudioUnit.deviceID != device.id {
                try input.auAudioUnit.setDeviceID(device.id)
            }
            guard input.auAudioUnit.deviceID == device.id else { throw HandsError.bad("input device mismatch") }
        }
        // setDeviceID can leave the node output cached at the system mic's rate
        // and channel count (e.g. AirPods 24 kHz mono → BlackHole 48 kHz stereo).
        // A tap using that stale format can start successfully but receive no buffers.
        let inFmt = voiceProcessing ? input.outputFormat(forBus: 0) : input.inputFormat(forBus: 0)
        guard inFmt.sampleRate > 0, inFmt.channelCount > 0 else { throw HandsError.bad("no audio input device") }
        // Voice processing delivers several channels; the echo-cancelled voice is channel 0.
        monoIn = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inFmt.sampleRate, channels: 1, interleaved: false)
        converter = AVAudioConverter(from: monoIn!, to: fmt16)
        input.installTap(onBus: 0, bufferSize: AVAudioFrameCount(inFmt.sampleRate / 20), format: inFmt) { [weak self] buf, _ in
            self?.ingest(buf)
        }
        do {
            if voiceProcessing {
                attachPlayer()
                engine.prepare()
                try engine.start()
                try preparePlayback()
            } else {
                mic.prepare()
                try mic.start()
                guard input.auAudioUnit.deviceID == device.id else { throw HandsError.bad("input device changed during start") }
                try startOutputOnly()
            }
        } catch { input.removeTap(onBus: 0); throw error }
        inputDevice = device
        failedDevice = nil
        inputProblem = ""
        recoveryAttempts = 0
        Log.info("voice: mic \(device.name) \(inFmt.sampleRate) Hz × \(inFmt.channelCount) → 16 kHz units (AEC \(voiceProcessing ? "on" : "off"), output \(engine.outputNode.auAudioUnit.deviceID))")
    }

    private func startOutputOnly() throws {
        // After voice processing was on, the engine's output path must be wired again before a plain start.
        _ = engine.outputNode
        engine.connect(engine.mainMixerNode, to: engine.outputNode, format: nil)
        attachPlayer()
        engine.prepare()
        try engine.start()
        try preparePlayback()
    }

    private func preparePlayback() throws {
        if !Self.safeRoute { player.play(); return }
        // Don't start an empty player during a device change. The first buffer starts it.
        guard engine.isRunning, player.engine === engine else { throw HandsError.bad("audio route changed") }
    }

    private func attachPlayer() {
        if player.engine == nil { engine.attach(player) }
        engine.connect(player, to: engine.mainMixerNode, format: fmt24)
    }

    /// Deaf mode's input: silence in real-time 50 ms chunks, so units keep flowing at the model's pace.
    private func startSilence() throws {
        fakeTimer?.cancel()
        let t = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "genie.silence"))
        t.schedule(deadline: .now() + 0.05, repeating: 0.05)
        let zero = [Float](repeating: 0, count: 800)
        t.setEventHandler { [weak self] in self?.append16k(zero) }
        t.resume()
        fakeTimer = t
    }

    private func startFake(_ path: String) throws {
        let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
        guard let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: AVAudioFrameCount(file.length)) else {
            throw HandsError.bad("cannot read \(path)")
        }
        try file.read(into: buf)
        let conv = AVAudioConverter(from: file.processingFormat, to: fmt16)!
        let out = AVAudioPCMBuffer(pcmFormat: fmt16, frameCapacity: AVAudioFrameCount(Double(buf.frameLength) * 16000 / file.processingFormat.sampleRate) + 1024)!
        var fed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .endOfStream; return nil }
            fed = true; status.pointee = .haveData; return buf
        }
        fakeSamples = Array(UnsafeBufferPointer(start: out.floatChannelData![0], count: Int(out.frameLength)))
        fakePos = 0
        usingFakeMic = true
        // Real-time pacing: 50 ms chunks; after the file ends, keep streaming silence.
        let t = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "genie.fakemic"))
        t.schedule(deadline: .now() + 0.05, repeating: 0.05)
        t.setEventHandler { [weak self] in
            guard let self else { return }
            let n = 800
            var chunk = [Float](repeating: 0, count: n)
            if self.fakePos < self.fakeSamples.count {
                let m = min(n, self.fakeSamples.count - self.fakePos)
                chunk.replaceSubrange(0..<m, with: self.fakeSamples[self.fakePos..<self.fakePos + m])
                self.fakePos += m
            }
            self.append16k(chunk)
        }
        t.resume()
        fakeTimer = t
        Log.info("voice: fake mic from \(path) (\(String(format: "%.1f", Double(fakeSamples.count) / 16000)) s)")
    }

    // MARK: Capture

    private func ingest(_ buf: AVAudioPCMBuffer) {
        guard let conv = converter, let monoFmt = monoIn, let src = buf.floatChannelData,
              let mono = AVAudioPCMBuffer(pcmFormat: monoFmt, frameCapacity: buf.frameLength) else { return }
        mono.frameLength = buf.frameLength
        mono.floatChannelData![0].update(from: src[0], count: Int(buf.frameLength))   // channel 0 = processed voice
        let ratio = 16000 / monoFmt.sampleRate
        guard let out = AVAudioPCMBuffer(pcmFormat: fmt16, frameCapacity: AVAudioFrameCount(Double(buf.frameLength) * ratio) + 64) else { return }
        var fed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true; status.pointee = .haveData; return mono
        }
        guard err == nil, let ch = out.floatChannelData else { return }
        append16k(Array(UnsafeBufferPointer(start: ch[0], count: Int(out.frameLength))))
    }

    private func append16k(_ samples: [Float]) {
        var units: [(Data, [Float])] = []
        var level: Float = 0
        lock.lock()
        let hold = holdUplink
        for var s in samples {
            if injectPos < injected.count { s += injected[injectPos]; injectPos += 1 }
            if hold { s = 0 }
            acc.append(s); frameAcc.append(s)
            if frameAcc.count == 800 {   // 50 ms
                let rms = sqrt(frameAcc.reduce(0) { $0 + $1 * $1 } / 800)
                let db = 20 * log10(max(rms, 1e-7))
                levels.append(db)
                level = max(level, min(max((db + 50) / 40, 0), 1))
                frameAcc.removeAll(keepingCapacity: true)
            }
            if acc.count == packetSamples {
                let data = acc.withUnsafeBufferPointer { Data(buffer: $0) }
                units.append((data, levels))
                acc.removeAll(keepingCapacity: true); levels.removeAll(keepingCapacity: true)
            }
        }
        lock.unlock()
        if level > 0 {
            // Barge-in reflex: the user talks over Genie → duck playback right away (O5 decides whether to stop).
            if level > 0.45 && isSpeaking && !usingFakeMic { duckUntil = CACurrentMediaTime() + 0.5 }
            player.volume = muted ? 0 : (CACurrentMediaTime() < duckUntil ? 0.35 : 1)
            let l = level
            DispatchQueue.main.async { self.onLevel?(l) }
        }
        for u in units { DispatchQueue.main.async { self.onUnit?(u.0, u.1) } }
    }

    /// Mix a WAV file into the mic stream from now on (as if the user said it). Returns its duration.
    func inject(_ path: String) throws -> Double {
        let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
        guard let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: AVAudioFrameCount(file.length)) else {
            throw HandsError.bad("cannot read \(path)")
        }
        try file.read(into: buf)
        let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: file.processingFormat.sampleRate, channels: 1, interleaved: false)!
        let src = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: buf.frameLength)!
        src.frameLength = buf.frameLength
        if let f = buf.floatChannelData { src.floatChannelData![0].update(from: f[0], count: Int(buf.frameLength)) }
        else if let i = buf.int16ChannelData { for k in 0..<Int(buf.frameLength) { src.floatChannelData![0][k] = Float(i[0][k]) / 32768 } }
        let conv = AVAudioConverter(from: mono, to: fmt16)!
        let out = AVAudioPCMBuffer(pcmFormat: fmt16, frameCapacity: AVAudioFrameCount(Double(src.frameLength) * 16000 / mono.sampleRate) + 1024)!
        var fed = false
        var err: NSError?
        conv.convert(to: out, error: &err) { _, st in
            if fed { st.pointee = .endOfStream; return nil }
            fed = true; st.pointee = .haveData; return src
        }
        let samples = Array(UnsafeBufferPointer(start: out.floatChannelData![0], count: Int(out.frameLength)))
        lock.lock()
        let queuedAhead = Double(max(0, injected.count - injectPos)) / 16000
        injected = Array(injected[min(injectPos, injected.count)...]) + samples
        injectPos = 0
        lock.unlock()
        Recorder.shared.addAudio16k(samples, at: CACurrentMediaTime() + queuedAhead)
        return Double(samples.count) / 16000
    }

    // MARK: Playback

    /// Queue 24 kHz float32 speech. Returns (seconds until this chunk starts, its duration).
    @discardableResult
    func play(_ pcm: Data) -> (delay: Double, duration: Double) {
        let n = pcm.count / 4
        guard n > 0, running, engine.isRunning, let buf = AVAudioPCMBuffer(pcmFormat: fmt24, frameCapacity: AVAudioFrameCount(n)) else { return (0, 0) }
        buf.frameLength = AVAudioFrameCount(n)
        pcm.withUnsafeBytes { raw in
            buf.floatChannelData![0].update(from: raw.bindMemory(to: Float.self).baseAddress!, count: n)
        }
        if Self.safeRoute {
            guard !outputInterrupted else { return (0, 0) }
            player.volume = muted ? 0 : 1
            guard GenieQueueAudio(engine, player, buf) else {
                outputInterrupted = true
                Log.warn("voice: playback route interrupted, rebuilding audio")
                scheduleRouteCheck()
                return (0, 0)
            }
        }
        let now = CACurrentMediaTime()
        let dur = Double(n) / 24000
        let start = max(now, playEnds)
        playEnds = start + dur
        var env: [Float] = []
        env.reserveCapacity(n / 480 + 1)
        pcm.withUnsafeBytes { raw in
            let f = raw.bindMemory(to: Float.self)
            var i = 0
            while i < n {
                let e = min(i + 480, n)
                var acc: Float = 0
                for j in i..<e { acc += f[j] * f[j] }
                let db = 20 * log10(max((acc / Float(e - i)).squareRoot(), 1e-7))
                env.append(min(max((db + 50) / 30, 0), 1))
                i = e
            }
        }
        outEnv.removeAll { $0.start + Double($0.values.count) * 0.02 < now - 1 }
        outEnv.append((start, env))
        if Recorder.shared.recording {
            Recorder.shared.addAudio(pcm.withUnsafeBytes { Array($0.bindMemory(to: Float.self).prefix(n)) }, at: start)
        }
        if !Self.safeRoute {
            if !player.isPlaying { player.play() }
            player.volume = muted ? 0 : 1
            player.scheduleBuffer(buf, completionHandler: nil)
        }
        return (start - now, dur)
    }

    /// Drop everything still queued (Genie was interrupted).
    func flush() {
        player.stop()
        playEnds = CACurrentMediaTime()
        outEnv.removeAll()
        if !Self.safeRoute && running && engine.isRunning { player.play() }
    }
}
