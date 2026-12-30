import AppKit
import AVFoundation
import ScreenCaptureKit

/// Demo recorder (`sys.record_start` / `sys.record_stop`): the main display with Genie's own windows included,
/// H.264 at up to 60 fps, plus a WAV on the same timeline holding everything Genie said and every line that was
/// injected as the user's voice. Video t = 0 is the first captured frame; the WAV is trimmed to match.
final class Recorder: NSObject, SCStreamOutput, SCStreamDelegate {
    static let shared = Recorder()

    private let q = DispatchQueue(label: "genie.recorder")
    private var stream: SCStream?
    private var writer: AVAssetWriter?
    private var input: AVAssetWriterInput?
    private var videoURL: URL?
    private var sessionStarted = false
    private var frames = 0
    private(set) var recording = false

    /// Host time (CACurrentMediaTime clock) when recording was requested, and of the first frame.
    private var tReq: CFTimeInterval = 0
    private var t0: CFTimeInterval = 0
    private let lock = NSLock()
    private var audio: [Float] = []            // 24 kHz, starts at tReq
    static let rate = 24000.0

    // MARK: Control

    func start(_ p: [String: Any], reply: @escaping Router.Reply) {
        guard !recording else { reply(.failure(HandsError(code: "busy", message: "already recording"))); return }
        let path = p.str("path") ?? "/tmp/genie-rec.mov"
        let width = Int(p.num("width") ?? 1920)
        let fps = Int(p.num("fps") ?? 60)
        SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true) { content, err in
            DispatchQueue.main.async {
                guard let content, let display = content.displays.first(where: { $0.displayID == CGMainDisplayID() }) ?? content.displays.first else {
                    reply(.failure(HandsError(code: "capture_failed", message: "\(err.map { "\($0)" } ?? "no display")"))); return
                }
                do { try self.begin(display: display, path: path, width: width, fps: fps); reply(.success(["path": path, "t_req": self.tReq])) }
                catch { reply(.failure(HandsError(code: "capture_failed", message: "\(error)"))) }
            }
        }
    }

    private func begin(display: SCDisplay, path: String, width: Int, fps: Int) throws {
        let url = URL(fileURLWithPath: path)
        try? FileManager.default.removeItem(at: url)
        let w = width - width % 2
        var h = Int((Double(w) * Double(display.height) / Double(display.width)).rounded())
        h -= h % 2

        let filter = SCContentFilter(display: display, excludingWindows: [])   // include Genie's own windows
        let cfg = SCStreamConfiguration()
        cfg.width = w; cfg.height = h
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps))
        cfg.pixelFormat = kCVPixelFormatType_32BGRA
        cfg.showsCursor = true
        cfg.queueDepth = 8

        let wr = try AVAssetWriter(outputURL: url, fileType: .mov)
        let inp = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: w, AVVideoHeightKey: h,
            AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: 18_000_000, AVVideoExpectedSourceFrameRateKey: fps,
                                              AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel]])
        inp.expectsMediaDataInRealTime = true
        wr.add(inp)

        let s = SCStream(filter: filter, configuration: cfg, delegate: self)
        try s.addStreamOutput(self, type: .screen, sampleHandlerQueue: q)
        writer = wr; input = inp; stream = s; videoURL = url
        sessionStarted = false; frames = 0
        lock.lock(); audio = []; lock.unlock()
        tReq = CACurrentMediaTime(); t0 = 0
        recording = true
        s.startCapture { err in if let err { Log.error("recorder: \(err)") } }
        Log.info("recording → \(path) \(w)×\(h)@\(fps)")
    }

    func stop(_ p: [String: Any], reply: @escaping Router.Reply) {
        guard recording, let s = stream else { reply(.failure(HandsError(code: "idle", message: "not recording"))); return }
        recording = false
        s.stopCapture { _ in
            self.q.async {
                guard let wr = self.writer, let inp = self.input, let url = self.videoURL else { return }
                let end = CMClockGetTime(CMClockGetHostTimeClock())
                if self.sessionStarted { wr.endSession(atSourceTime: end) }
                inp.markAsFinished()
                wr.finishWriting {
                    let wav = url.deletingPathExtension().appendingPathExtension("wav")
                    let dur = self.writeAudio(to: wav, until: end.seconds)
                    let info: [String: Any] = ["video": url.path, "audio": wav.path, "frames": self.frames,
                                               "t0": self.t0, "t_req": self.tReq, "duration": end.seconds - self.t0, "audio_seconds": dur,
                                               "status": wr.status == .completed ? "ok" : "\(wr.error.map { "\($0)" } ?? "failed")"]
                    self.stream = nil; self.writer = nil; self.input = nil
                    Log.info("recording saved: \(url.path) (\(self.frames) frames)")
                    DispatchQueue.main.async { reply(.success(info)) }
                }
            }
        }
    }

    // MARK: Audio timeline

    /// Place 24 kHz samples on the timeline at host time `at` (mixing with anything already there).
    func addAudio(_ samples: [Float], at: CFTimeInterval) {
        guard recording, !samples.isEmpty else { return }
        let start = Int(((at - tReq) * Recorder.rate).rounded())
        guard start >= 0 else { return }
        lock.lock()
        if audio.count < start + samples.count { audio += Array(repeating: 0, count: start + samples.count - audio.count) }
        for (i, v) in samples.enumerated() { audio[start + i] += v }
        lock.unlock()
    }
    /// Same, for 16 kHz samples (user lines injected into the mic stream).
    func addAudio16k(_ samples: [Float], at: CFTimeInterval) {
        guard recording, samples.count > 1 else { return }
        let n = Int(Double(samples.count) * 1.5)
        var out = [Float](repeating: 0, count: n)
        for i in 0..<n {
            let x = Double(i) / 1.5, k = Int(x), f = Float(x - Double(k))
            out[i] = k + 1 < samples.count ? samples[k] * (1 - f) + samples[k + 1] * f : samples[samples.count - 1]
        }
        addAudio(out, at: at)
    }

    private func writeAudio(to url: URL, until end: Double) -> Double {
        lock.lock(); var a = audio; lock.unlock()
        let skip = max(0, Int(((t0 > 0 ? t0 : tReq) - tReq) * Recorder.rate))
        let total = max(0, Int((end - (t0 > 0 ? t0 : tReq)) * Recorder.rate))
        a = skip < a.count ? Array(a[skip...]) : []
        if a.count < total { a += Array(repeating: 0, count: total - a.count) } else { a = Array(a.prefix(total)) }
        var data = Data()
        func u32(_ v: UInt32) { var x = v.littleEndian; data.append(Data(bytes: &x, count: 4)) }
        func u16(_ v: UInt16) { var x = v.littleEndian; data.append(Data(bytes: &x, count: 2)) }
        let bytes = UInt32(a.count * 2)
        data.append("RIFF".data(using: .ascii)!); u32(36 + bytes); data.append("WAVE".data(using: .ascii)!)
        data.append("fmt ".data(using: .ascii)!); u32(16); u16(1); u16(1); u32(24000); u32(48000); u16(2); u16(16)
        data.append("data".data(using: .ascii)!); u32(bytes)
        var pcm = [Int16](repeating: 0, count: a.count)
        for i in a.indices { pcm[i] = Int16(max(-1, min(1, a[i])) * 32767) }
        pcm.withUnsafeBytes { data.append(contentsOf: $0) }
        try? data.write(to: url)
        return Double(a.count) / Recorder.rate
    }

    // MARK: SCStreamOutput

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, recording, let wr = writer, let inp = input, sb.isValid else { return }
        guard let atts = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let raw = atts.first?[.status] as? Int, let st = SCFrameStatus(rawValue: raw), st == .complete else { return }
        let pts = CMSampleBufferGetPresentationTimeStamp(sb)
        if !sessionStarted {
            guard wr.startWriting() else { Log.error("recorder: \(String(describing: wr.error))"); return }
            wr.startSession(atSourceTime: pts)
            sessionStarted = true
            t0 = pts.seconds
            Log.info("recorder: first frame pts=\(pts.seconds) host=\(CACurrentMediaTime())")
        }
        if inp.isReadyForMoreMediaData { inp.append(sb); frames += 1 }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) { Log.error("recorder stopped: \(error)") }
}
