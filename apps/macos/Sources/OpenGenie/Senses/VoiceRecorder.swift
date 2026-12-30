import AVFoundation
import AppKit

/// "用我自己的声音" (docs/07 · 声音): the settings page shows a passage, the user reads it, and the clip becomes a voice
/// Genie speaks with. A plain AVAudioRecorder on the raw mic — the clip should be the voice as it is, not the echo-
/// cancelled stream the duplex session hears — while that session hears silence, so Genie doesn't answer the reading.
final class VoiceRecorder: NSObject, AVAudioRecorderDelegate {
    static let shared = VoiceRecorder()
    static let maxSeconds: Double = 20

    private var rec: AVAudioRecorder?
    private var url: URL?
    private var meter: Timer?
    /// 0…1 loudness and seconds so far, ~20 times a second while recording.
    var onLevel: ((Float, Double) -> Void)?
    /// The recording stopped by itself (reached maxSeconds): the finished clip, like stop() returns.
    var onFinished: (([String: Any]) -> Void)?

    var recording: Bool { rec != nil }

    func start(done: @escaping (Result<[String: Any], HandsError>) -> Void) {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: break
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .audio) { ok in
                onMain { ok ? self.start(done: done) : done(.failure(Self.noMic)) }
            }
            return
        default:
            done(.failure(Self.noMic)); return
        }
        cancel()
        let u = FileManager.default.temporaryDirectory.appendingPathComponent("og-voice-\(UUID().uuidString.prefix(8)).wav")
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 24000, AVNumberOfChannelsKey: 1,
                                       AVLinearPCMBitDepthKey: 16, AVLinearPCMIsFloatKey: false, AVLinearPCMIsBigEndianKey: false]
        do {
            let r = try AVAudioRecorder(url: u, settings: settings)
            r.isMeteringEnabled = true
            r.delegate = self
            guard r.prepareToRecord(), r.record(forDuration: Self.maxSeconds) else {
                done(.failure(HandsError(code: "record", message: "麦克风没能开始录音"))); return
            }
            rec = r
            url = u
        } catch {
            done(.failure(HandsError(code: "record", message: "麦克风没能开始录音：\(error.localizedDescription)"))); return
        }
        VoiceIO.shared.holdUplink = true   // Genie hears silence while you read
        meter = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            guard let self, let r = self.rec else { return }
            r.updateMeters()
            let db = r.averagePower(forChannel: 0)
            self.onLevel?(min(max((db + 52) / 42, 0), 1), r.currentTime)
        }
        Log.info("voice recording started")
        done(.success(["max": Self.maxSeconds]))
    }

    /// Stop and hand back the clip: {path, seconds}.
    func stop() -> Result<[String: Any], HandsError> {
        guard let r = rec, let u = url else { return .failure(HandsError(code: "idle", message: "没有在录音")) }
        let secs = r.currentTime
        release()
        r.stop()
        return .success(["path": u.path, "seconds": secs])
    }

    func cancel() {
        guard let r = rec else { return }
        release()
        r.stop()
        r.deleteRecording()
    }

    func audioRecorderDidFinishRecording(_ r: AVAudioRecorder, successfully ok: Bool) {
        guard r === rec, let u = url else { return }   // ours, and it ran out of time (stop()/cancel() release first)
        release()
        onFinished?(["path": u.path, "seconds": Self.maxSeconds, "auto": true, "ok": ok])
    }

    private func release() {
        meter?.invalidate()
        meter = nil
        rec = nil
        VoiceIO.shared.holdUplink = false
    }

    private static let noMic = HandsError(code: "mic", message: "没有麦克风权限：在「系统设置 › 隐私与安全性 › 麦克风」里允许 OpenGenie")
}
