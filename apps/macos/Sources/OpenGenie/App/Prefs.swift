import AppKit
import ServiceManagement

/// App-side preferences (UserDefaults `co.opengenie.app`). Models, prompts and memory live in genie-core (docs/07).
enum Prefs {
    private static let d = UserDefaults.standard

    static func load() {
        let env = ProcessInfo.processInfo.environment
        d.register(defaults: [
            "tts": env["GENIE_TTS"] != "0",
            "speak": true,
            "hands": true,
            "eyes": true,
            "autoUpdate": true,
            "mistTone": env["OPENGENIE_MIST_TONE"] ?? "dark",
            "theme": "starlight",
            "idleActs": true,
            "idleActEvery": 120.0,
            "idleActLength": 15.0,
            "musicAct": true,
        ])
        Theme.load()
        Mist.shared.tts = tts
        VoiceIO.shared.muted = !speak
        Hands.shared.enabled = hands
    }

    /// Empty UID follows the system input. Keep the name to identify an unplugged mic.
    static var voiceInputUID: String { d.string(forKey: "voiceInputUID") ?? "" }
    static var voiceInputName: String { d.string(forKey: "voiceInputName") ?? "" }
    static func setVoiceInput(_ input: VoiceInput?) {
        d.set(input?.uid, forKey: "voiceInputUID")
        d.set(input?.name, forKey: "voiceInputName")
    }

    static var tts: Bool {
        get { d.bool(forKey: "tts") }
        set { d.set(newValue, forKey: "tts"); Mist.shared.tts = newValue && speak }
    }
    /// Genie's own voice: the duplex model's audio and spoken replies. Off: it is silent, text still appears.
    static var speak: Bool {
        get { d.bool(forKey: "speak") }
        set { d.set(newValue, forKey: "speak"); VoiceIO.shared.muted = !newValue; Mist.shared.tts = tts && newValue }
    }
    static var hands: Bool {
        get { d.bool(forKey: "hands") }
        set { d.set(newValue, forKey: "hands"); Hands.shared.enabled = newValue }
    }
    /// Genie may look at the screen at all: frames for the voice front, screenshots and OCR for the brain.
    /// Off: the front gets a blank frame and `see.screenshot` / `see.ocr` are refused (AX text still works).
    static var eyes: Bool {
        get { d.bool(forKey: "eyes") }
        set { d.set(newValue, forKey: "eyes") }
    }
    /// Check GitHub Releases for a newer build every few hours (Genie mentions it when it's quiet).
    static var autoUpdate: Bool {
        get { d.bool(forKey: "autoUpdate") }
        set { d.set(newValue, forKey: "autoUpdate") }
    }
    /// A version the user said not to mention again.
    static var skippedUpdate: String? {
        get { d.string(forKey: "skippedUpdate") }
        set { d.set(newValue, forKey: "skippedUpdate") }
    }
    /// "稍后": don't mention an update again before this.
    static var remindUpdateAfter: Date? {
        get { d.object(forKey: "remindUpdateAfter") as? Date }
        set { d.set(newValue, forKey: "remindUpdateAfter") }
    }
    /// What was in the mist input box when it was last closed without sending, so opening it shows it again.
    static var mistDraft: String {
        get { d.string(forKey: "mistDraft") ?? "" }
        set { d.set(newValue, forKey: "mistDraft") }
    }
    /// Where the user dragged the orb (global CG point); nil = its home under the notch.
    static var orbHome: CGPoint? {
        get {
            if let a = d.array(forKey: "orbHome") as? [Double], a.count == 2 { return CGPoint(x: a[0], y: a[1]) }
            return nil
        }
        set {
            if let p = newValue { d.set([Double(p.x), Double(p.y)], forKey: "orbHome") } else { d.removeObject(forKey: "orbHome") }
        }
    }
    /// Colour theme id (Theme.all).
    static var theme: String {
        get { d.string(forKey: "theme") ?? "starlight" }
        set { d.set(Theme.all.contains { $0.id == newValue } ? newValue : "starlight", forKey: "theme") }
    }
    /// Idle acts (docs/02 §5.7): little things the orb does on its own while nobody needs it.
    static var idleActs: Bool {
        get { d.object(forKey: "idleActs") == nil ? true : d.bool(forKey: "idleActs") }
        set { d.set(newValue, forKey: "idleActs") }
    }
    /// About how often (seconds between acts, randomised ±40 %).
    static var idleActEvery: Double {
        get { let v = d.double(forKey: "idleActEvery"); return v > 0 ? v : 120 }
        set { d.set(min(max(newValue, 15), 1800), forKey: "idleActEvery") }
    }
    /// About how long one act lasts (seconds, randomised ±15 %).
    static var idleActLength: Double {
        get { let v = d.double(forKey: "idleActLength"); return v > 0 ? v : 15 }
        set { d.set(min(max(newValue, 4), 120), forKey: "idleActLength") }
    }
    /// Put the headphones on while a music app is playing.
    static var musicAct: Bool {
        get { d.object(forKey: "musicAct") == nil ? true : d.bool(forKey: "musicAct") }
        set { d.set(newValue, forKey: "musicAct") }
    }

    /// Bring the cards back after a restart (设置 › 卡片 › 重启后恢复卡片).
    static var restoreCards: Bool {
        get { d.object(forKey: "restoreCards") == nil ? true : d.bool(forKey: "restoreCards") }
        set { d.set(newValue, forKey: "restoreCards") }
    }

    /// The first-run walk-through (欢迎引导) is done (or was skipped, or this Mac was set up before it existed).
    static var onboarded: Bool {
        get { d.bool(forKey: "onboarded") }
        set { d.set(newValue, forKey: "onboarded") }
    }

    /// Cards fold to the nearest screen edge on a right-click; this can force one side: auto | left | right.
    static var cardDockSide: String {
        get { d.string(forKey: "cardDockSide") ?? "auto" }
        set { d.set(["auto", "left", "right"].contains(newValue) ? newValue : "auto", forKey: "cardDockSide") }
    }

    /// dark | light | auto
    static var mistTone: String {
        get { d.string(forKey: "mistTone") ?? "dark" }
        set { d.set(newValue, forKey: "mistTone"); Mist.shared.setTone(newValue) }
    }

    // MARK: Quiet mutes (the quiet tool and the hover fan)

    /// Deadline for a muted sense: -1 = until the user turns it back on; absent = not muted. (Tenths of "epoch seconds".)
    static func muteDeadline(_ sense: String) -> Double? { d.object(forKey: "mute.\(sense)") as? Double }
    static func setMuteDeadline(_ sense: String, _ v: Double?) {
        if let v { d.set(v, forKey: "mute.\(sense)") } else { d.removeObject(forKey: "mute.\(sense)") }
    }
    /// What the sense was before the mute, to restore it when the time is up.
    static func mutePrior(_ sense: String) -> Bool? { d.object(forKey: "mute.\(sense).prior") as? Bool }
    static func setMutePrior(_ sense: String, _ v: Bool?) {
        if let v { d.set(v, forKey: "mute.\(sense).prior") } else { d.removeObject(forKey: "mute.\(sense).prior") }
    }

    // MARK: Launch at login

    /// on | off | approval (the user must allow it in System Settings › General › Login Items)
    static var loginStatus: String {
        switch SMAppService.mainApp.status {
        case .enabled: return "on"
        case .requiresApproval: return "approval"
        default: return "off"
        }
    }
    static func setLaunchAtLogin(_ on: Bool) throws {
        if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
    }
}
