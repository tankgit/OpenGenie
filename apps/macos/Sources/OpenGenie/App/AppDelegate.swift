import AppKit
import AVFoundation
import ScreenCaptureKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var statusItem: NSStatusItem?
    private let core = CoreSupervisor()
    private var started = false
    private var taskActive = false
    private var activeOperation: String?
    private var sigterm: DispatchSourceSignal?
    /// App Nap freezes WebKit timers when Genie sits in the background: a card polling a local service would stall on
    /// "连接中…". User-initiated activity keeps the pages running (the system may still sleep).
    private var liveActivity: NSObjectProtocol?

    func applicationDidFinishLaunching(_ note: Notification) {
        Log.info("OpenGenie starting (pid \(ProcessInfo.processInfo.processIdentifier))")
        liveActivity = ProcessInfo.processInfo.beginActivity(options: [.userInitiatedAllowingIdleSystemSleep],
                                                             reason: "Genie's cards stay live")
        // Treat a SIGTERM like the menu's Quit, including the child teardown.
        signal(SIGTERM, SIG_IGN)
        let src = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        src.setEventHandler { NSApp.terminate(nil) }
        src.resume()
        sigterm = src
        if let i = CommandLine.arguments.firstIndex(of: "--aec-echo"), i + 1 < CommandLine.arguments.count {
            let path = CommandLine.arguments[i + 1]
            DispatchQueue.global().async { AECTest.echo(path); DispatchQueue.main.async { NSApp.terminate(nil) } }
            return
        }
        if CommandLine.arguments.contains("--aec-test") {
            DispatchQueue.global().async { AECTest.run(); DispatchQueue.main.async { NSApp.terminate(nil) } }
            return
        }
        if CommandLine.arguments.contains("--web-snap") {
            let dir = URL(fileURLWithPath: CommandLine.arguments.last ?? "/tmp/opengenie-snap")
            SelfTest.snapAll(to: dir) { NSApp.terminate(nil) }
            return
        }
        guard AppInstance.acquire() else { NSApp.terminate(nil); return }
        started = true
        Prefs.load()
        restoreMutes()   // a permanent quiet from an earlier run applies before anything starts
        NSApp.applicationIconImage = AppIcon.make()
        NSApp.mainMenu = mainMenu()
        // A first run asks for the three permissions one at a time in the welcome walk-through, not all at once here.
        if Prefs.onboarded { requestPermissions() } else { watchFirstRun() }
        Stage.shared.start()
        wireInput()
        wireUI()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { Cards.shared.restoreSession() }   // last session's cards
        setupStatusItem()
        Bridge.shared.onConnected = { [weak self] in
            self?.core.connected()
            Stage.shared.ember.play(.hello)
            CoreLink.shared.connectionChanged()
            DebugWindow.shared.connectionChanged()
            Cards.shared.reportServices(force: true)   // genie-core (re)connected: which card services are in use
            // A permanent mute from an earlier run is re-applied once the core can hear us.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { self?.restoreMutes() }
        }
        Bridge.shared.onDisconnected = { [weak self] in
            Mist.shared.voiceRetry(nil)
            self?.core.disconnected()
            if Hands.shared.busy { Hands.shared.interrupt(.cancel) }
            if VoiceSession.shared.active { VoiceSession.shared.stop() }
            self?.updateTaskState(["active": false])
            if let id = Mist.shared.chipsId, id.hasPrefix("lpq_") { Mist.shared.clearChoices(id: id) }
            CoreLink.shared.connectionChanged()
            DebugWindow.shared.connectionChanged()
        }
        SettingsWindow.shared.setVoice = { [weak self] on in self?.setSense("hear", on) }
        SettingsWindow.shared.restartCore = { [weak self] in self?.restartCore() }
        Updater.shared.onChange = { SettingsWindow.shared.pushApp() }
        SavedCards.shared.onChange = { SettingsWindow.shared.pushApp() }   // 设置 › 卡片 follows saves made on cards
        Updater.shared.start()
        MusicWatch.shared.onChange = { SettingsWindow.shared.pushApp() }
        MusicWatch.shared.start()
        core.start()
        if CommandLine.arguments.contains("--debug-window") { DebugWindow.shared.show() }
        // What the orb shows about its senses: connecting, can it hear (mic), can it see (video frames to the front).
        senseTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in
            AppDelegate.updateSenses()
            if Mist.shared.inputIdle { Mist.shared.cancelInput() }   // an empty box left open lets go
        }
    }

    private var senseTimer: Timer?

    /// 听 is on: the ears are open and there is a voice model to talk to. The session itself may be (re)connecting —
    /// or asleep, which is what 听 off does now — so this is not `VoiceIO.listening`.
    static var earsOn: Bool { !VoiceIO.shared.deaf && CoreLink.shared.status.dict("front")?.bool("enabled") != false }

    static func updateSenses() {
        let front = CoreLink.shared.status.dict("front")?.str("state")
        let hearing = VoiceIO.shared.listening
        // Seeing is its own sense: the 看 switch and the screen-recording permission.
        // LivePilot uses an audio-only O5 session while the backend CUA observer captures
        // screenshots through the bridge, so O5 frame transport must not turn the eyes into ××.
        Stage.shared.ember.senses = Ember.Senses(
            hearing: hearing,
            seeing: Prefs.eyes && Capture.permitted,
            connecting: !Bridge.shared.isConnected || front == "connecting" || front == "error")
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        SettingsWindow.shared.show()   // clicking the Dock icon while settings are around
        return false
    }

    func applicationWillTerminate(_ note: Notification) {
        guard started else { return }  // duplicate App and self-tests own nothing
        senseTimer?.invalidate()
        Cards.shared.saveSession()
        core.stop()
    }

    // MARK: Permissions

    /// First run (docs/07 · 欢迎引导): once genie-core reports in, a Mac whose brain is already set up (it was in use
    /// before the walk-through existed) is simply marked done; otherwise the walk-through opens. If the core never
    /// answers, it opens anyway after a while — it waits for the core itself.
    private var firstRunObserver: NSObjectProtocol?
    private func watchFirstRun() {
        let decide = { [weak self] (timedOut: Bool) in
            guard let self, !Prefs.onboarded, self.firstRunObserver != nil else { return }
            let brain = CoreLink.shared.status["brain"] as? [String: Any]
            guard brain != nil || timedOut else { return }
            if let o = self.firstRunObserver { NotificationCenter.default.removeObserver(o) }
            self.firstRunObserver = nil
            if (brain?["configured"] as? Bool) == true {
                Prefs.onboarded = true
                Log.info("welcome: this Mac is already set up; no walk-through")
                self.requestPermissions()
            } else {
                Log.info("welcome: first run, opening the walk-through")
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { SettingsWindow.shared.showWelcome() }
            }
        }
        firstRunObserver = NotificationCenter.default.addObserver(forName: .genieCoreStatus, object: nil, queue: .main) { _ in decide(false) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 25) { decide(true) }
    }

    @objc private func openWelcome() { SettingsWindow.shared.showWelcome() }

    private func requestPermissions() {
        if ProcessInfo.processInfo.environment["OPENGENIE_NO_PROMPT"] == "1" { return }
        if !AX.trusted {
            let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(opts)
        }
        if !Capture.permitted {
            _ = CGRequestScreenCaptureAccess()
            // Actually asking ScreenCaptureKit for content is what registers the app in the Screen Recording list.
            Task.detached { _ = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true) }
        }
        let mic = AVCaptureDevice.authorizationStatus(for: .audio)
        if mic == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { ok in Log.info("microphone permission: \(ok ? "granted" : "denied")") }
        }
        Log.info("permissions: accessibility=\(AX.trusted) screen=\(Capture.permitted) mic=\(mic.rawValue)")
    }

    // MARK: Wiring

    private func wireInput() {
        let input = InputWatch.shared
        input.onOptionHold = { Pointing.shared.hold($0) }
        input.onShiftDuringHold = { Pointing.shared.addCurrent() }
        input.onOptionDoubleTap = { Pointing.shared.summon() }
        input.onAskDuringHold = { Pointing.shared.ask(at: $0) }
        input.onEsc = { [weak self] in self?.escape() }
        input.start()
        Hotkey.handler = { Pointing.shared.summon() }
        Hotkey.register()

        Hands.shared.onInterrupted = { reason in
            onMain { Bridge.shared.emit("hands.interrupted", ["reason": reason == .user ? "user" : "cancel"]) }
        }
    }

    private func escape() {
        if Mist.shared.inputMode { return }   // the mist handles its own Esc
        if Hands.shared.busy || taskActive {
            Hands.shared.interrupt(.cancel)
            Stage.shared.flinch()
            Mist.shared.stopSpeaking()
            Bridge.shared.emit("user.cancel", [:])
            Stage.shared.setMode(.ambient)
        } else if !Pointing.shared.voiceReferents().isEmpty {
            Pointing.shared.cancelPicks()
            Pointing.shared.clearLocked()
        }
    }

    // Only the core owns task lifetime. A typed reply, a local control or a
    // connector answer need not start an operation, and may not send an end.
    func updateTaskState(_ d: [String: Any]) {
        let stage = Stage.shared
        let group = d["operation"] as? String
        if d["active"] as? Bool == true {
            if let group { Mist.shared.beginOperation(group) }
            if !taskActive || (group != nil && group != activeOperation) {
                stage.beginOperationSpace(livePilot: group != nil)
                if !Mist.shared.inputMode { stage.setMode(.thinking) }
            }
            taskActive = true
            activeOperation = group
            return
        }
        if let group, let activeOperation, group != activeOperation { return }
        taskActive = false
        activeOperation = nil
        Mist.shared.finishOperation(group)
        stage.endOperationSpace()
        switch d["outcome"] as? String {
        case "done": stage.ember.play(.happy)
        case "failed": stage.ember.play(.shake)
        case "need_input", "needs_confirmation": stage.ember.play(.surprise)
        default: break
        }
    }

    private func wireUI() {
        Mist.shared.onSubmit = { [weak self] text, question in
            let refs = Pointing.shared.locked
            guard !text.trimmingCharacters(in: .whitespaces).isEmpty else { Pointing.shared.clearLocked(); return }
            if !Bridge.shared.isConnected {
                let hint = Bridge.shared.managed ? "大脑还没连上。若持续离线，请在菜单里点「重启大脑」。" : "正在等待外部大脑连接。"
                Mist.shared.say(hint, voice: false)
                Pointing.shared.clearLocked(after: 3)
                return
            }
            let mode = ProcessInfo.processInfo.environment["GENIE_SKYDIVE"]?.lowercased() ?? ""
            if question == nil && !VoiceSession.shared.skydive && ["", "off", "0", "false"].contains(mode) {
                // Classic gives immediate feedback before its front answers.
                self?.taskActive = true
                Stage.shared.setMode(.thinking)
            } else if Stage.shared.aura.mode == .attentive { Stage.shared.setMode(.ambient) }
            var request: [String: Any] = [
                "text": text,
                "referents": refs.map { $0.json },
                "pointer": Geo.mouse().jsonArray,
            ]
            if let question { request["question_id"] = question }
            Bridge.shared.emit("user.request", request)
        }
        Mist.shared.onInputCancel = {
            Pointing.shared.clearLocked()
            Pointing.shared.cancelPicks()
        }
        Cards.shared.onAction = { id, action, spec in
            var d: [String: Any] = ["card": id, "action": action]
            if let spec { d["spec"] = spec }   // the card as the user sees it: the brain needs it to update the right card
            Bridge.shared.emit("ui.action", d)
        }
        Mist.shared.onChoice = { id, action in
            if id == Updater.choiceId { Updater.shared.choice(action); return }   // update chips are the app's own business
            Bridge.shared.emit("ui.action", ["card": id, "action": action])
        }
        Cards.shared.onClosed = { id in Bridge.shared.emit("ui.closed", ["card": id]) }
        // live sources (docs/02 §7.12): the app fetches, the card shows
        CardSources.shared.deliver = { id, d in Cards.shared.panels[id]?.call("GenieUI.data", d) }
        NotificationCenter.default.addObserver(forName: .genieTaskState, object: nil, queue: .main) { [weak self] n in
            if let state = n.object as? [String: Any] { self?.updateTaskState(state) }
        }
        OrbHandle.shared.onClick = { [weak self] in self?.orbClicked() }
        OrbHandle.shared.onHover = { on in
            if on { SenseFan.shared.show() } else { SenseFan.shared.hoverEnded() }
        }
        OrbHandle.shared.onMenu = { [weak self] event, view in
            guard let self else { return }
            let menu = NSMenu()
            self.fillMenu(menu)
            NSMenu.popUpContextMenu(menu, with: event, for: view)
        }
    }

    /// Left-click on the orb: open the input under it; a second click closes it again.
    private func orbClicked() {
        Stage.shared.userActivity()
        if Mist.shared.inputMode { Mist.shared.cancelInput(); return }
        Stage.shared.ember.play(.surprise)
        Pointing.shared.summon(fromOrb: true)
    }

    // MARK: Status menu (menu-bar icon and right-click on the orb share it)

    private func setupStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = AppDelegate.menuIcon()
        item.button?.toolTip = "OpenGenie"
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        statusItem = item
    }

    func menuWillOpen(_ menu: NSMenu) {
        if menu === statusItem?.menu { fillMenu(menu) }
    }

    /// The Genie menu: who it is and what it is doing, the three switches people actually flip, then the way in to
    /// everything else (settings, memory). Permission problems surface here only when something is missing.
    private func fillMenu(_ menu: NSMenu) {
        menu.removeAllItems()
        menu.autoenablesItems = false

        let head = NSMenuItem()
        head.view = MenuHeaderView(name: CoreLink.shared.name, summary: CoreLink.shared.summary)
        menu.addItem(head)
        menu.addItem(.separator())

        menu.addItem(item("和 \(CoreLink.shared.name) 说…", "text.bubble", #selector(summon), key: " ", mods: [.control, .option]))
        menu.addItem(.separator())
        let voiceOn = AppDelegate.earsOn
        menu.addItem(item("语音对话", "waveform", #selector(toggleEar), on: voiceOn))
        menu.addItem(item("允许操作电脑", "cursorarrow.click.2", #selector(toggleHands), on: Prefs.hands))
        menu.addItem(item("朗读回答", "speaker.wave.2", #selector(toggleTTS), on: Prefs.tts))

        let micOK = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
        let missing: [(String, Selector)] = [
            (AX.trusted, "辅助功能", #selector(openAXSettings)),
            (Capture.permitted, "屏幕录制", #selector(openScreenSettings)),
            (micOK, "麦克风", #selector(openMicSettings)),
        ].filter { !$0.0 }.map { ($0.1, $0.2) }
        if !missing.isEmpty {
            menu.addItem(.separator())
            menu.addItem(section("需要授权"))
            for (name, sel) in missing {
                let it = item("打开\(name)权限…", "exclamationmark.triangle.fill", sel)
                it.image = symbol("exclamationmark.triangle.fill", color: .systemOrange)
                menu.addItem(it)
            }
        }

        menu.addItem(.separator())
        menu.addItem(item("记忆…", "brain", #selector(openMemory)))
        menu.addItem(item("欢迎引导…", "sparkles.rectangle.stack", #selector(openWelcome)))
        menu.addItem(item("设置…", "gearshape", #selector(openSettings), key: ","))
        menu.addItem(item("调试台…", "waveform.path.ecg", #selector(openDebug), key: "d", mods: [.command, .shift]))

        let demos = NSMenu()
        for (title, sel) in [("框住所有窗口", #selector(demoFrames)), ("灵砂字形与键帽", #selector(demoGlyphs)),
                             ("琉璃卡", #selector(demoCard)), ("字幕", #selector(demoMist))] {
            demos.addItem(item(title, nil, sel))
        }
        let demo = item("演示", "sparkles", nil)
        demo.submenu = demos
        menu.addItem(demo)
        let u = Updater.shared
        if let r = u.latest, u.state == .available || u.state == .ready {
            menu.addItem(item("更新到 \(r.version)…", "arrow.down.circle", #selector(installUpdate)))
        } else {
            menu.addItem(item("检查更新…", "arrow.triangle.2.circlepath", #selector(checkUpdate)))
        }
        menu.addItem(item("重启大脑", "arrow.clockwise", #selector(restartCoreAction)))
        menu.addItem(.separator())
        menu.addItem(item("退出 OpenGenie", "power", #selector(quit), key: "q"))
    }

    @objc private func openDebug() { DebugWindow.shared.show() }
    @objc private func checkUpdate() { Updater.shared.check(manual: true, tell: true) }
    @objc private func installUpdate() { Updater.shared.announceIfQuiet(force: true) }

    private func item(_ title: String, _ sym: String?, _ sel: Selector?, key: String = "",
                      mods: NSEvent.ModifierFlags = [.command], on: Bool? = nil) -> NSMenuItem {
        let it = NSMenuItem(title: title, action: sel, keyEquivalent: key)
        if !key.isEmpty { it.keyEquivalentModifierMask = mods }
        it.target = self
        if let sym { it.image = symbol(sym) }
        if let on { it.state = on ? .on : .off }
        return it
    }

    private func section(_ title: String) -> NSMenuItem {
        if #available(macOS 14.0, *) { return NSMenuItem.sectionHeader(title: title) }
        let i = NSMenuItem(title: title, action: nil, keyEquivalent: ""); i.isEnabled = false; return i
    }

    private func symbol(_ name: String, color: NSColor? = nil) -> NSImage? {
        var cfg = NSImage.SymbolConfiguration(pointSize: 13, weight: .regular)
        if let color { cfg = cfg.applying(.init(paletteColors: [color])) }
        return NSImage(systemSymbolName: name, accessibilityDescription: nil)?.withSymbolConfiguration(cfg)
    }

    @objc private func openAXSettings() {
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")!)
    }
    @objc private func openScreenSettings() {
        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!)
    }
    @objc private func openMicSettings() {
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { _ in }
        } else {
            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")!)
        }
    }
    @objc private func toggleHands() { setSense("act", !Prefs.hands) }
    @objc private func toggleTTS() { Prefs.tts.toggle(); SettingsWindow.shared.pushApp() }
    @objc private func toggleEar() { setSense("hear", !AppDelegate.earsOn) }
    @objc private func openSettings() { SettingsWindow.shared.show() }
    @objc private func openMemory() { SettingsWindow.shared.show(section: "memory") }
    @objc private func restartCoreAction() { restartCore() }

    /// 听 on/off. Off closes the ears; genie-core then also hangs up the duplex session (no model is kept running for
    /// nothing) and Genie's lines show as subtitles until 听 is back on, when it reconnects and catches up (docs/07).
    func setVoice(_ on: Bool, by: String = "user") {
        if on, let front = CoreLink.shared.status.dict("front"), front.bool("enabled") == false {
            // text mode (the duplex front is turned off): voice on means turning the front on; genie-core restarts with it
            CoreLink.shared.call("settings.set", ["values": ["front.enabled": true]]) { r in
                if case .failure(let e) = r { Log.warn("enable front: \(e.message)") }
            }
            return
        }
        VoiceIO.shared.setDeaf(!on) { [weak self] ok in
            if !ok { Log.warn("voice: could not \(on ? "open" : "close") the ears") }
            Bridge.shared.emit("voice.state", ["on": true, "hearing": VoiceIO.shared.listening, "ears": !VoiceIO.shared.deaf])
            self?.reportSense("hear", by: by)
            AppDelegate.updateSenses()
            SettingsWindow.shared.pushApp()
            SenseFan.shared.refresh()
        }
        if on && !VoiceIO.shared.running {
            Bridge.shared.emit("voice.state", ["on": true, "ears": true])   // core (re)starts the duplex session
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { SettingsWindow.shared.pushApp() }
    }

    // MARK: Senses — the quiet tool and the hover fan (docs/02 §5.7, docs/07)

    private static let senseNames = ["hear", "speak", "see", "act"]
    private var muteTimers: [String: Timer] = [:]

    func senseOn(_ s: String) -> Bool {
        switch s {
        case "hear": return AppDelegate.earsOn
        case "speak": return Prefs.speak
        case "see": return Prefs.eyes
        case "act": return Prefs.hands
        default: return true
        }
    }

    func senseState() -> [String: Any] {
        var d: [String: Any] = [:]
        for s in Self.senseNames { d[s] = senseOn(s) }
        var m: [String: Double] = [:]
        for s in Self.senseNames { if let dl = Prefs.muteDeadline(s) { m[s] = dl } }
        d["mute"] = m
        return d
    }

    /// Tell genie-core when a sense really changed, and why (the user, the quiet tool, its timer, a restart), so Genie
    /// can say later "you closed my eyes at 10:20" and pick up where it left off (docs/07 · 接着聊).
    private var reportedSenses: [String: Bool] = [:]
    func reportSense(_ s: String, by: String) {
        let on = senseOn(s)
        guard reportedSenses[s] != on else { return }
        let first = reportedSenses[s] == nil
        reportedSenses[s] = on
        var d: [String: Any] = ["sense": s, "on": on, "by": first ? "startup" : by]
        if let dl = Prefs.muteDeadline(s) { d["until"] = dl }
        Bridge.shared.emit("sense.changed", d)
    }

    /// A user flip (fan bubble, menu, settings): it also ends any quiet mute on that sense.
    func setSense(_ s: String, _ on: Bool) {
        clearMute(s)
        applySense(s, on, by: "user")
        SettingsWindow.shared.pushApp()
        SenseFan.shared.refresh()
    }

    /// The quiet tool: mute these senses for `seconds` (0 = until the user turns them back on).
    @discardableResult
    func muteSenses(_ names: [String], seconds: Double) -> [String: Any] {
        let now = Date().timeIntervalSince1970
        var until: [String: Double] = [:]
        for s in names where Self.senseNames.contains(s) {
            if Prefs.muteDeadline(s) == nil { Prefs.setMutePrior(s, senseOn(s)) }
            let deadline = seconds > 0 ? now + seconds : -1
            Prefs.setMuteDeadline(s, deadline)
            applySense(s, false, by: "quiet")
            scheduleRestore(s, deadline: deadline)
            until[s] = deadline
        }
        SettingsWindow.shared.pushApp()
        SenseFan.shared.refresh()
        Log.info("quiet: \(names.joined(separator: ",")) for \(seconds > 0 ? "\(Int(seconds))s" : "good (permanent)")")
        return ["on": senseState(), "until": until]
    }

    /// Re-apply mutes saved from an earlier run (permanent ones survive restarts; timed ones expire).
    func restoreMutes() {
        let now = Date().timeIntervalSince1970
        for s in Self.senseNames {
            guard let dl = Prefs.muteDeadline(s) else { continue }
            if dl > 0 && dl <= now { clearMute(s); continue }
            applySense(s, false, by: "quiet")
            scheduleRestore(s, deadline: dl)
        }
        SettingsWindow.shared.pushApp()
        SenseFan.shared.refresh()
    }

    private func applySense(_ s: String, _ on: Bool, by: String) {
        switch s {
        case "hear": setVoice(on, by: by); return   // reported once the ears really switched
        case "speak": Prefs.speak = on
        case "see": Prefs.eyes = on
        case "act": Prefs.hands = on
        default: break
        }
        reportSense(s, by: by)
    }

    private func clearMute(_ s: String) {
        Prefs.setMuteDeadline(s, nil)
        Prefs.setMutePrior(s, nil)
        muteTimers[s]?.invalidate()
        muteTimers[s] = nil
    }

    private func scheduleRestore(_ s: String, deadline: Double) {
        muteTimers[s]?.invalidate()
        muteTimers[s] = nil
        guard deadline > 0 else { return }   // permanent: only the user ends it
        let delay = deadline - Date().timeIntervalSince1970
        guard delay > 0 else { restoreSense(s); return }
        muteTimers[s] = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            self?.restoreSense(s)
        }
    }

    private func restoreSense(_ s: String) {
        let prior = Prefs.mutePrior(s) ?? true
        clearMute(s)
        applySense(s, prior, by: "timer")
        SettingsWindow.shared.pushApp()
        SenseFan.shared.refresh()
        Log.info("sense \(s) restored after quiet")
    }

    func restartCore() { core.restart() }

    // From a menu the pointer is on the menu, not on something the user means: open under the orb like a click on it.
    @objc private func summon() { DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { Pointing.shared.summon(fromOrb: true) } }
    @objc private func quit() { NSApp.terminate(nil) }

    // MARK: Main menu (only visible while the settings window makes Genie a regular app)

    private func mainMenu() -> NSMenu {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let app = NSMenu()
        app.addItem(NSMenuItem(title: "关于 OpenGenie", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: ""))
        app.addItem(.separator())
        let prefs = NSMenuItem(title: "设置…", action: #selector(openSettings), keyEquivalent: ","); prefs.target = self
        app.addItem(prefs)
        app.addItem(item("调试台…", "waveform.path.ecg", #selector(openDebug), key: "d", mods: [.command, .shift]))
        app.addItem(.separator())
        app.addItem(NSMenuItem(title: "隐藏 OpenGenie", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h"))
        app.addItem(.separator())
        let q = NSMenuItem(title: "退出 OpenGenie", action: #selector(quit), keyEquivalent: "q"); q.target = self
        app.addItem(q)
        appItem.submenu = app

        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "编辑")
        edit.addItem(NSMenuItem(title: "撤销", action: Selector(("undo:")), keyEquivalent: "z"))
        let redo = NSMenuItem(title: "重做", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]; edit.addItem(redo)
        edit.addItem(.separator())
        edit.addItem(NSMenuItem(title: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x"))
        edit.addItem(NSMenuItem(title: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c"))
        edit.addItem(NSMenuItem(title: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v"))
        edit.addItem(NSMenuItem(title: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a"))
        editItem.submenu = edit

        let winItem = NSMenuItem(); main.addItem(winItem)
        let win = NSMenu(title: "窗口")
        win.addItem(NSMenuItem(title: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"))
        win.addItem(NSMenuItem(title: "关闭", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w"))
        winItem.submenu = win
        NSApp.windowsMenu = win
        return main
    }

    @objc private func demoFrames() {
        DispatchQueue.global().async {
            let wins = Array(Windows.list().prefix(9))
            DispatchQueue.main.async {
                for (i, w) in wins.enumerated() {
                    DispatchQueue.main.asyncAfter(deadline: .now() + Double(i) * 0.12) {
                        Stage.shared.frame("demo\(i)", target: .window(w.id), rect: w.frame, style: .window,
                                           label: w.displayName, number: i + 1, hue: i == 0 ? Hue.tide : Hue.ion, ttl: 7)
                    }
                }
            }
        }
    }
    @objc private func demoGlyphs() {
        let c = Stage.shared.emberCenter
        Stage.shared.setMode(.engaged)
        Stage.shared.glyph("demo", text: "GENIE ✓", center: c + CGPoint(x: 0, y: 80), cell: 5, hue: Hue.orchid, ttl: 3)
        Stage.shared.keycap("cmd+shift+t", near: c + CGPoint(x: -60, y: 120), ttl: 3)
        Stage.shared.hand(at: c + CGPoint(x: 140, y: 200))
        Stage.shared.point("demo-p", target: .point(c + CGPoint(x: 140, y: 200)), rect: CGRect(origin: c + CGPoint(x: 100, y: 200), size: CGSize(width: 80, height: 24)), ttl: 3)
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { Stage.shared.hideHand(); Stage.shared.setMode(.ambient) }
    }
    @objc private func demoCard() {
        let anchor = Windows.list().first?.frame
        Cards.shared.show(id: nil, spec: SelfTest.sampleCard, anchor: anchor)
    }
    @objc private func demoMist() {
        Mist.shared.say("你好，我是 Genie。按住 ⌥ 指给我看，双击 ⌥ 告诉我要做什么。", voice: false)
    }

    static func menuIcon() -> NSImage {
        let img = NSImage(size: NSSize(width: 18, height: 18), flipped: true) { _ in
            NSColor.black.setFill()
            let lit = [(2, 0), (1, 1), (2, 1), (3, 1), (0, 2), (1, 2), (2, 2), (3, 2), (4, 2), (1, 3), (2, 3), (3, 3), (2, 4)]
            for (x, y) in lit { NSBezierPath(rect: NSRect(x: 2 + CGFloat(x) * 3, y: 2 + CGFloat(y) * 3, width: 2.2, height: 2.2)).fill() }
            return true
        }
        img.isTemplate = true
        return img
    }
}

extension Notification.Name {
    static let genieTaskState = Notification.Name("genie.task.state")
}
