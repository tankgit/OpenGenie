import AppKit
import CoreAudio

/// Is music playing right now? (docs/02 §5.7 · 听歌)
///
/// "A music app is open and making sound": on macOS 14.2+ CoreAudio lists the processes that are outputting audio,
/// so we can ask whether the music app itself (or one of its helpers) is playing — not Genie's own voice, not a video
/// in the browser. Older systems fall back to "a music app is running and the output device is in use, and it isn't
/// Genie talking". No permission is needed for either. Polled every 2.5 s; cheap.
final class MusicWatch {
    static let shared = MusicWatch()

    /// Bundle-id prefixes of music / audio players (helpers share the prefix).
    static let players: [String: String] = [
        "com.apple.Music": "音乐", "com.spotify.client": "Spotify", "com.netease.163music": "网易云音乐",
        "com.tencent.QQMusicMac": "QQ 音乐", "com.kugou.": "酷狗音乐", "cn.kuwo.": "酷我音乐", "com.kuwo.": "酷我音乐",
        "com.apple.podcasts": "播客", "com.tidal.desktop": "TIDAL", "com.deezer.": "Deezer", "com.amazon.music": "Amazon Music",
        "com.coppertino.Vox": "VOX", "com.foobar2000.": "foobar2000", "com.swinsian.": "Swinsian", "sh.cider.": "Cider",
        "com.ximalaya.": "喜马拉雅", "com.youtube.music": "YouTube Music",
    ]

    private(set) var playing = false
    /// The player that is playing (a display name), when known.
    private(set) var app: String?
    var onChange: (() -> Void)?
    private var timer: Timer?
    private var quietSince: CFTimeInterval?

    func start() {
        guard timer == nil else { return }
        timer = Timer.scheduledTimer(withTimeInterval: 2.5, repeats: true) { [weak self] _ in self?.poll() }
        poll()
    }

    private func poll() {
        let apps = NSWorkspace.shared.runningApplications.compactMap { a -> (String, pid_t)? in
            guard let b = a.bundleIdentifier, MusicWatch.name(for: b) != nil else { return nil }
            return (b, a.processIdentifier)
        }
        var now: String? = nil
        if !apps.isEmpty {
            if #available(macOS 14.2, *), let outputs = MusicWatch.outputtingProcesses() {
                let pids = Set(apps.map { $0.1 })
                if let hit = outputs.first(where: { pids.contains($0.pid) || ($0.bundle.map { MusicWatch.name(for: $0) != nil } ?? false) }) {
                    now = hit.bundle.flatMap(MusicWatch.name(for:)) ?? apps.first.flatMap { MusicWatch.name(for: $0.0) }
                }
            } else if MusicWatch.outputDeviceRunning() && !VoiceIO.shared.isSpeaking {
                now = MusicWatch.name(for: apps[0].0)
            }
        }
        // A short gap between songs is still "listening": only stop after a few quiet seconds.
        var on = now != nil
        if on { quietSince = nil } else if playing {
            let t = CACurrentMediaTime()
            if quietSince == nil { quietSince = t }
            if t - (quietSince ?? t) < 6 { on = true }
        }
        if on != playing || (on && now != nil && now != app) {
            if on != playing { Log.info(on ? "music: playing in \(now ?? "a player")" : "music: stopped") }
            playing = on
            if let now { app = now } else if !on { app = nil }
            onChange?()
        }
    }

    static func name(for bundle: String) -> String? {
        if let n = players[bundle] { return n }
        return players.first { bundle.hasPrefix($0.key) }?.value
    }

    // MARK: CoreAudio

    private struct Output { let pid: pid_t; let bundle: String? }

    /// Processes currently sending audio to an output (macOS 14.2+). nil when the API isn't there.
    @available(macOS 14.2, *)
    private static func outputtingProcesses() -> [Output]? {
        // kAudioHardwarePropertyProcessObjectList 'prs#', kAudioProcessPropertyIsRunningOutput 'piro',
        // kAudioProcessPropertyPID 'ppid', kAudioProcessPropertyBundleID 'pbid'
        let list = objects(AudioObjectID(kAudioObjectSystemObject), 0x7072_7323)
        guard !list.isEmpty else { return nil }
        var out: [Output] = []
        for obj in list where (uint32(obj, 0x7069_726F) ?? 0) != 0 {
            let pid = pid_t(bitPattern: uint32(obj, 0x7070_6964) ?? 0)
            if pid == ProcessInfo.processInfo.processIdentifier { continue }   // Genie's own voice
            out.append(Output(pid: pid, bundle: string(obj, 0x7062_6964)))
        }
        return out
    }

    /// Fallback: something is using the default output device.
    private static func outputDeviceRunning() -> Bool {
        var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDefaultOutputDevice,
                                              mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
        var dev = AudioObjectID(0)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &dev) == noErr, dev != 0 else {
            return false
        }
        return (uint32(dev, kAudioDevicePropertyDeviceIsRunningSomewhere) ?? 0) != 0
    }

    private static func address(_ sel: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
        AudioObjectPropertyAddress(mSelector: sel, mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    }

    private static func objects(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector) -> [AudioObjectID] {
        var addr = address(sel)
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(obj, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
        var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
        guard AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &ids) == noErr else { return [] }
        return ids
    }

    private static func uint32(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector) -> UInt32? {
        var addr = address(sel)
        var v: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        return AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &v) == noErr ? v : nil
    }

    private static func string(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector) -> String? {
        var addr = address(sel)
        var ref: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &ref) == noErr, let r = ref else { return nil }
        let s = r.takeRetainedValue() as String
        return s.isEmpty ? nil : s
    }
}
