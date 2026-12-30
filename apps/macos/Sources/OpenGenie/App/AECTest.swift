import AVFoundation

/// `OpenGenie --aec-test`: tries several ways to bring up an echo-cancelled AVAudioEngine and logs which work.
/// Must run as OpenGenie.app (microphone permission belongs to the bundle), e.g. `open -n OpenGenie.app --args --aec-test`.
enum AECTest {
    static func run() {
        Log.info("aec-test: mic permission = \(AVCaptureDevice.authorizationStatus(for: .audio).rawValue)")
        let variants: [(String, (AVAudioEngine) throws -> Void)] = [
            ("A current order: VP on input → tap → player → start", { e in
                try e.inputNode.setVoiceProcessingEnabled(true)
                tap(e); player(e); e.prepare(); try e.start()
            }),
            ("B touch output+mixer first, VP on input, explicit mixer→output", { e in
                _ = e.outputNode; _ = e.mainMixerNode
                try e.inputNode.setVoiceProcessingEnabled(true)
                e.connect(e.mainMixerNode, to: e.outputNode, format: nil)
                tap(e); player(e); e.prepare(); try e.start()
            }),
            ("C VP on output node first, then input", { e in
                try e.outputNode.setVoiceProcessingEnabled(true)
                try e.inputNode.setVoiceProcessingEnabled(true)
                tap(e); player(e); e.prepare(); try e.start()
            }),
            ("D VP on input, start before tap", { e in
                try e.inputNode.setVoiceProcessingEnabled(true)
                player(e); e.prepare(); try e.start(); tap(e)
            }),
            ("E VP on input, mono tap format", { e in
                try e.inputNode.setVoiceProcessingEnabled(true)
                let hw = e.inputNode.outputFormat(forBus: 0)
                let mono = AVAudioFormat(standardFormatWithSampleRate: hw.sampleRate, channels: 1)
                e.inputNode.installTap(onBus: 0, bufferSize: 2400, format: mono) { _, _ in }
                player(e); e.prepare(); try e.start()
            }),
            ("F VP on input, no player node", { e in
                try e.inputNode.setVoiceProcessingEnabled(true)
                tap(e); e.prepare(); try e.start()
            }),
            ("G VP on input, mixer→output at hw output format", { e in
                try e.inputNode.setVoiceProcessingEnabled(true)
                let outFmt = e.outputNode.inputFormat(forBus: 0)
                Log.info("aec-test:   output node input format \(outFmt)")
                let fmt = AVAudioFormat(standardFormatWithSampleRate: outFmt.sampleRate > 0 ? outFmt.sampleRate : 48000, channels: 1)
                e.connect(e.mainMixerNode, to: e.outputNode, format: fmt)
                tap(e); player(e); e.prepare(); try e.start()
            }),
        ]
        for (name, body) in variants {
            let e = AVAudioEngine()
            let hwIn = e.inputNode.inputFormat(forBus: 0), hwOut = e.outputNode.outputFormat(forBus: 0)
            do {
                try body(e)
                var frames = 0
                let sem = DispatchSemaphore(value: 0)
                e.inputNode.removeTap(onBus: 0)
                e.inputNode.installTap(onBus: 0, bufferSize: 2400, format: e.inputNode.outputFormat(forBus: 0)) { b, _ in
                    frames += Int(b.frameLength); if frames > 24000 { sem.signal() }
                }
                let got = sem.wait(timeout: .now() + 2) == .success
                Log.info("aec-test: ✓ \(name) | in \(e.inputNode.outputFormat(forBus: 0)) | VP=\(e.inputNode.isVoiceProcessingEnabled) | audio flowing=\(got)")
            } catch {
                Log.info("aec-test: ✗ \(name) | hwIn \(hwIn.sampleRate)×\(hwIn.channelCount) hwOut \(hwOut.sampleRate)×\(hwOut.channelCount) | \(error)")
            }
            e.inputNode.removeTap(onBus: 0)
            e.stop()
            try? e.inputNode.setVoiceProcessingEnabled(false)
            e.reset()
            Thread.sleep(forTimeInterval: 0.3)
        }
        Log.info("aec-test: done")
    }

    /// Plays speech through the speakers and measures how much of it the mic picks up, with and without AEC.
    static func echo(_ path: String) {
        guard let file = try? AVAudioFile(forReading: URL(fileURLWithPath: path)),
              let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: AVAudioFrameCount(file.length)),
              (try? file.read(into: buf)) != nil else { Log.error("aec-echo: cannot read \(path)"); return }
        let seconds = Double(buf.frameLength) / file.processingFormat.sampleRate
        for vp in [false, true] {
            let e = AVAudioEngine()
            _ = e.outputNode; _ = e.mainMixerNode
            do {
                if vp {
                    try e.inputNode.setVoiceProcessingEnabled(true)
                    e.connect(e.mainMixerNode, to: e.outputNode, format: nil)
                }
                let p = AVAudioPlayerNode()
                e.attach(p); e.connect(p, to: e.mainMixerNode, format: file.processingFormat)
                var sum: Double = 0, n = 0, quietSum: Double = 0, qn = 0
                var playing = false
                let f = e.inputNode.outputFormat(forBus: 0)
                e.inputNode.installTap(onBus: 0, bufferSize: 2400, format: f) { b, _ in
                    let c = b.floatChannelData![0]
                    var acc: Double = 0
                    for i in 0..<Int(b.frameLength) { acc += Double(c[i] * c[i]) }
                    if playing { sum += acc; n += Int(b.frameLength) } else { quietSum += acc; qn += Int(b.frameLength) }
                }
                e.prepare(); try e.start()
                Thread.sleep(forTimeInterval: 1.0)          // room noise baseline
                playing = true
                p.scheduleBuffer(buf, completionHandler: nil); p.play()
                Thread.sleep(forTimeInterval: seconds + 0.2)
                playing = false
                let db = { (s: Double, k: Int) in 10 * log10(max(s / Double(max(k, 1)), 1e-12)) }
                Log.info(String(format: "aec-echo: AEC %@ | room %.1f dBFS | during playback %.1f dBFS (ch0 of %d)",
                                vp ? "ON " : "OFF", db(quietSum, qn), db(sum, n), Int(f.channelCount)))
            } catch {
                Log.info("aec-echo: AEC \(vp ? "ON" : "OFF") failed: \(error)")
            }
            e.inputNode.removeTap(onBus: 0); e.stop(); try? e.inputNode.setVoiceProcessingEnabled(false); e.reset()
            Thread.sleep(forTimeInterval: 0.5)
        }
        Log.info("aec-echo: done")
    }

    private static func tap(_ e: AVAudioEngine) {
        let f = e.inputNode.outputFormat(forBus: 0)
        e.inputNode.installTap(onBus: 0, bufferSize: AVAudioFrameCount(max(f.sampleRate, 16000) / 20), format: f) { _, _ in }
    }

    private static func player(_ e: AVAudioEngine) {
        let p = AVAudioPlayerNode()
        e.attach(p)
        e.connect(p, to: e.mainMixerNode, format: AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 24000, channels: 1, interleaved: false))
    }
}
