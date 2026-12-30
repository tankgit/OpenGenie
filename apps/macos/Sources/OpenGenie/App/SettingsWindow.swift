import AppKit
import AVFoundation
import CoreImage
import ScreenCaptureKit
import UniformTypeIdentifiers
import WebKit

/// The settings window: a dark vibrant window hosting `web/settings.html`.
/// JS calls `genie.call(method, params)`; `app.*` methods are answered here, everything else goes to genie-core
/// through CoreLink (docs/07). Pushes `core` and `app` events to the page as state changes.
final class SettingsWindow: NSObject, NSWindowDelegate, WKScriptMessageHandler, WKNavigationDelegate {
    static let shared = SettingsWindow()

    private var window: NSWindow?
    private var web: SettingsWebView?
    private var loaded = false
    private var queued: [String] = []
    /// Called when Genie's voice should be switched on/off (shared with the menu).
    var setVoice: ((Bool) -> Void)?
    var restartCore: (() -> Void)?

    var isVisible: Bool { window?.isVisible ?? false }

    func show(section: String? = nil) {
        let w = window ?? make()
        window = w
        if let s = section { js("Settings.go(\(Self.json(s)))") }
        // A saved frame can point at a display that is gone (or mostly off-screen): bring it back.
        let visible = NSScreen.screens.map { $0.visibleFrame.intersection(w.frame).area }.max() ?? 0
        if visible < w.frame.area * 0.6 { place(w) }
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
        Log.info("settings window at \(w.frame) on \(w.screen?.localizedName ?? "no screen")")
        pushApp()
        pushCore()
    }

    /// The first-run walk-through (welcome.js): the settings window, centred, with Genie in the middle asking for what
    /// it needs one step at a time. Opened on a first run, or from the menu (欢迎引导…).
    func showWelcome() {
        let w = window ?? make()
        window = w
        place(w)
        js("Settings.welcome && Settings.welcome()")
        show()
        Stage.shared.ember.play(.hello)
    }

    /// The walk-through is done: the window folds into the orb on the desktop, which says hello and waits for the first
    /// real request (out loud when the voice is set up, otherwise the typing box opens).
    private func flyHome(voice: Bool, name: String) {
        guard let w = window else { return }
        let keep = w.frame
        let c = Geo.toAppKit(CGRect(x: Stage.shared.emberCenter.x - 18, y: Stage.shared.emberCenter.y - 18, width: 36, height: 36))
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.62
            ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.7, 0, 0.84, 0)
            w.animator().setFrame(c, display: true)
            w.animator().alphaValue = 0
        }, completionHandler: {
            w.setFrame(keep, display: false)   // the saved frame stays the real one
            w.close()
            w.alphaValue = 1
            Stage.shared.ember.play(.hello)
            let you = name.isEmpty ? "" : "，\(name)"
            let line = voice ? "我在这儿\(you)。直接跟我说话就行，比如：帮我看看这个窗口在讲什么。"
                             : "我在这儿\(you)。点一下我就能打字，比如：帮我看看这个窗口在讲什么。"
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                Mist.shared.speak(line)
                if !voice {   // no voice: the first request is typed — open the box under the orb
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2.8) { Mist.shared.beginInput(referents: [], near: nil) }
                }
            }
        })
    }

    private func make() -> NSWindow {
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1000, height: 700),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                         backing: .buffered, defer: false)
        w.title = "OpenGenie 设置"
        w.titlebarAppearsTransparent = true
        w.titleVisibility = .hidden
        w.isReleasedWhenClosed = false
        w.minSize = NSSize(width: 880, height: 600)
        w.appearance = NSAppearance(named: .darkAqua)
        w.collectionBehavior = [.fullScreenNone, .moveToActiveSpace]
        w.delegate = self
        if !w.setFrameUsingName("OpenGenieSettings") { place(w) }
        w.setFrameAutosaveName("OpenGenieSettings")

        let fx = NSVisualEffectView(frame: w.contentRect(forFrameRect: w.frame))
        fx.material = .underWindowBackground
        fx.blendingMode = .behindWindow
        fx.state = .active
        fx.autoresizingMask = [.width, .height]

        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(WeakScript(self), name: "genie")
        // No web inspector (and so no "Inspect Element") outside development: GENIE_WEB_INSPECTOR=1 brings it back.
        cfg.preferences.setValue(ProcessInfo.processInfo.environment["GENIE_WEB_INSPECTOR"] == "1", forKey: "developerExtrasEnabled")
        let v = SettingsWebView(frame: fx.bounds, configuration: cfg)
        v.autoresizingMask = [.width, .height]
        v.setValue(false, forKey: "drawsBackground")
        v.underPageBackgroundColor = .clear
        v.navigationDelegate = self
        fx.addSubview(v)
        w.contentView = fx
        web = v

        let dir = Resources.webDir
        v.loadFileURL(dir.appendingPathComponent("settings.html"), allowingReadAccessTo: dir)

        NotificationCenter.default.addObserver(self, selector: #selector(coreChanged), name: .genieCoreStatus, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(appBecameActive),
                                               name: NSApplication.didBecomeActiveNotification, object: nil)
        return w
    }

    /// Centre on the display under the pointer, a little above the middle, fitted inside its visible area.
    private func place(_ w: NSWindow) {
        let mouse = NSEvent.mouseLocation
        guard let s = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) ?? NSScreen.main ?? NSScreen.screens.first
        else { return }
        let vf = s.visibleFrame
        let size = NSSize(width: min(w.frame.width, vf.width - 40), height: min(w.frame.height, vf.height - 40))
        let origin = NSPoint(x: vf.midX - size.width / 2, y: vf.midY - size.height / 2 + min(40, (vf.height - size.height) / 4))
        w.setFrame(NSRect(origin: origin, size: size), display: false)
    }

    func windowWillClose(_ notification: Notification) {
        // WKWebView stays alive when the settings window closes. Commit the focused
        // model field even when the title-bar close button did not blur it.
        if loaded { js("Settings.commitModelField()") }
        VoiceRecorder.shared.cancel()   // closing mid-reading throws the take away
        // Back to a pure desktop presence: no Dock icon, no app menu.
        DispatchQueue.main.async { if !DebugWindow.shared.isOpen { NSApp.setActivationPolicy(.accessory) } }
    }

    @objc private func coreChanged() { pushCore() }
    /// Permissions may have been granted in System Settings meanwhile.
    @objc private func appBecameActive() { if isVisible { pushApp() } }

    // MARK: JS plumbing

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loaded = true
        let q = queued
        queued.removeAll()
        q.forEach { webView.evaluateJavaScript($0) }
        pushApp()
        pushCore()
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        // Links in the page open in the browser; the page itself never navigates away.
        if action.navigationType == .linkActivated, let url = action.request.url {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    private func js(_ s: String) {
        guard let web, loaded else { queued.append(s); return }
        web.evaluateJavaScript(s) { _, e in if let e { Log.warn("settings js: \(e)") } }
    }

    private static func json(_ v: Any) -> String {
        if let s = v as? String, let d = try? JSONSerialization.data(withJSONObject: [s]),
           let a = String(data: d, encoding: .utf8) { return String(a.dropFirst().dropLast()) }
        guard JSONSerialization.isValidJSONObject(v), let d = try? JSONSerialization.data(withJSONObject: v),
              let s = String(data: d, encoding: .utf8) else { return "null" }
        return s
    }

    private func emit(_ name: String, _ data: Any) { js("Settings.event(\(Self.json(name)), \(Self.json(data)))") }

    // The orb on the settings page mirrors the real Genie: its ears follow the mic, it talks when Genie talks.
    private var lastLevel: CFTimeInterval = 0
    func level(_ l: Float) {
        guard loaded, isVisible else { return }
        let now = CACurrentMediaTime()
        guard now - lastLevel > 0.045 else { return }
        lastLevel = now
        emit("level", Double(l))
    }
    func talk(after delay: Double, seconds: Double) {
        guard loaded, isVisible else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + max(0, delay)) { [weak self] in self?.emit("talk", ["seconds": seconds]) }
    }
    private func pushCore() {
        guard window != nil else { return }
        emit("core", ["connected": CoreLink.shared.connected, "status": CoreLink.shared.status])
    }
    func pushApp() {
        guard window != nil else { return }
        emit("app", appState())
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        if let msg = m.body as? [String: Any], msg.str("type") == "log" {
            Log.warn("settings page: \(msg.str("text") ?? "")")
            return
        }
        guard let msg = m.body as? [String: Any], msg.str("type") == "call", let id = msg.str("id"),
              let method = msg.str("method") else { return }
        let params = msg.dict("params") ?? [:]
        let finish: (Result<Any, HandsError>) -> Void = { [weak self] r in
            switch r {
            case .success(let v): self?.js("Settings.resolve(\(Self.json(id)), true, \(Self.json(v)))")
            case .failure(let e):
                self?.js("Settings.resolve(\(Self.json(id)), false, \(Self.json(["code": e.code, "message": e.message])))")
            }
        }
        if method.hasPrefix("app.") { app(method, params, finish) } else { CoreLink.shared.call(method, params, done: finish) }
    }

    // MARK: app.* methods

    private func appState() -> [String: Any] {
        let mic = AVCaptureDevice.authorizationStatus(for: .audio)
        let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/OpenGenie").path
        return [
            "version": Router.status()["version"] ?? "",
            "tts": Prefs.tts,
            "cardDock": Prefs.cardDockSide,
            "restoreCards": Prefs.restoreCards,
            "savedCards": ["count": SavedCards.shared.entries.count, "rev": SavedCards.shared.rev],
            "theme": Prefs.theme,
            "themes": Theme.catalog,
            "palette": Theme.css,
            "idleActs": Prefs.idleActs,
            "idleActEvery": Prefs.idleActEvery,
            "idleActLength": Prefs.idleActLength,
            "musicAct": Prefs.musicAct,
            "music": ["playing": MusicWatch.shared.playing, "app": MusicWatch.shared.app ?? ""],
            "acts": Ember.Act.allCases.map { ["id": $0.rawValue, "name": $0.title] } + PluginActs.catalog,
            "speak": Prefs.speak,
            "hands": Prefs.hands,
            "eyes": Prefs.eyes,
            "update": Updater.shared.json(),
            "mistTone": Prefs.mistTone,
            "login": Prefs.loginStatus,
            "voiceOn": AppDelegate.earsOn,
            "voiceInput": VoiceIO.shared.inputState,
            "coreConnected": CoreLink.shared.connected,
            "permissions": ["ax": AX.trusted, "screen": Capture.permitted,
                            "mic": mic == .authorized ? "granted" : (mic == .notDetermined ? "ask" : "denied")],
            "paths": ["logs": logs, "data": Resources.supportDir.path, "repo": Resources.repoDir?.path ?? ""],
        ]
    }

    private func app(_ method: String, _ p: [String: Any], _ done: @escaping (Result<Any, HandsError>) -> Void) {
        switch method {
        case "app.get":
            done(.success(appState()))
        case "app.set":
            let key = p.str("key") ?? ""
            switch key {
            case "tts": Prefs.tts = p.bool("value") ?? Prefs.tts
            case "cardDock": Prefs.cardDockSide = p.str("value") ?? "auto"
            case "restoreCards": Prefs.restoreCards = p.bool("value") ?? true; Cards.shared.saveSession()
            case "theme": Prefs.theme = p.str("value") ?? "starlight"; Theme.apply()
            case "idleActs": Prefs.idleActs = p.bool("value") ?? true
            case "idleActEvery": Prefs.idleActEvery = p.num("value") ?? 120
            case "idleActLength": Prefs.idleActLength = p.num("value") ?? 15
            case "musicAct": Prefs.musicAct = p.bool("value") ?? true
            case "speak": (NSApp.delegate as? AppDelegate)?.setSense("speak", p.bool("value") ?? Prefs.speak)
            case "hands": (NSApp.delegate as? AppDelegate)?.setSense("act", p.bool("value") ?? Prefs.hands)
            case "eyes": (NSApp.delegate as? AppDelegate)?.setSense("see", p.bool("value") ?? Prefs.eyes)
            case "autoUpdate": Prefs.autoUpdate = p.bool("value") ?? Prefs.autoUpdate
            case "mistTone": Prefs.mistTone = p.str("value") ?? Prefs.mistTone
            case "voiceOn": setVoice?(p.bool("value") ?? true)
            case "voiceInput":
                guard let uid = p.str("value") else { done(.failure(.bad("请选择收音设备。"))); return }
                do { try VoiceIO.shared.selectInput(uid) }
                catch { pushApp(); done(.failure(.bad("切换收音设备失败，请检查设备连接。"))); return }
            case "login":
                do { try Prefs.setLaunchAtLogin(p.bool("value") ?? false) }
                catch { done(.failure(HandsError(code: "login", message: "没能设置开机启动：\(error.localizedDescription)"))); return }
            default: done(.failure(.bad("unknown app setting \(key)"))); return
            }
            // voice state settles asynchronously
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in self?.pushApp() }
            done(.success(appState()))
        case "app.open":
            let urls: [String: String] = [
                "ax": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
                "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
                "mic": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
                "login": "x-apple.systempreferences:com.apple.LoginItems-Settings.extension",
            ]
            let t = p.str("target") ?? ""
            if t == "mic" && AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { _ in onMain { self.pushApp() } }
            } else if let s = urls[t], let u = URL(string: s) {
                NSWorkspace.shared.open(u)
            } else if let path = (appState()["paths"] as? [String: String])?[t], !path.isEmpty {
                NSWorkspace.shared.open(URL(fileURLWithPath: path))
            } else {
                done(.failure(.bad("unknown target \(t)"))); return
            }
            done(.success([String: Any]()))
        case "app.update":
            let u = Updater.shared
            switch p.str("action") ?? "" {
            case "check": u.check(manual: true)
            case "download": u.download()
            case "install": u.install()
            case "cancel": u.cancelDownload()
            case "later": u.later()
            case "skip": u.skip()
            case "announce": u.announceIfQuiet(force: true)
            default: done(.failure(.bad("unknown update action"))); return
            }
            done(.success(appState()))
        case "app.permit":   // 欢迎引导 · 感官: ask for one permission (the system's own prompt, or its settings pane)
            let t = p.str("target") ?? ""
            switch t {
            case "mic":
                switch AVCaptureDevice.authorizationStatus(for: .audio) {
                case .notDetermined: AVCaptureDevice.requestAccess(for: .audio) { _ in onMain { self.pushApp() } }
                case .authorized: break
                default: NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone")!)
                }
            case "screen":
                if !Capture.permitted {
                    // asking for content is what puts OpenGenie in the Screen Recording list; the first time macOS
                    // shows its own prompt, later it only opens the pane
                    if !CGRequestScreenCaptureAccess() {
                        Task.detached { _ = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true) }
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) {
                            if !Capture.permitted { NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!) }
                        }
                    }
                }
            case "ax":
                if !AX.trusted {
                    let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
                    _ = AXIsProcessTrustedWithOptions(opts)
                }
            default: done(.failure(.bad("unknown permission \(t)"))); return
            }
            done(.success(["ok": true]))
        case "app.welcomeDone":   // 欢迎引导 finished (or skipped: stay = keep the settings window)
            Prefs.onboarded = true
            Log.info("welcome: done\(p.bool("stay") == true ? " (skipped)" : "")")
            done(.success(["ok": true]))
            if p.bool("stay") != true { flyHome(voice: p.bool("voice") ?? false, name: p.str("name") ?? "") }
        case "app.orb":   // the desktop orb reacts along with the page's (欢迎引导)
            let alias = ["proud": "happy", "tilt": "look", "gulp": "nod", "wave": "hello", "dizzy": "wiggle"]
            if let e = p.str("emote"), let em = Ember.Emote(rawValue: alias[e] ?? e) { Stage.shared.ember.play(em) }
            done(.success(["ok": true]))
        case "app.relaunch":   // 「看」needs a fresh start after Screen Recording is switched on
            let pid = ProcessInfo.processInfo.processIdentifier
            let path = Bundle.main.bundlePath.replacingOccurrences(of: "'", with: "'\\''")
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/bin/sh")
            proc.arguments = ["-c", "while kill -0 \(pid) 2>/dev/null; do sleep 0.2; done; open '\(path)'"]
            do { try proc.run() } catch { done(.failure(.bad("没能重开：\(error.localizedDescription)"))); return }
            done(.success(["ok": true]))
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { NSApp.terminate(nil) }
        case "app.savedCards":   // 设置 › 卡片: the cards the user kept, with thumbnails
            done(.success(["cards": SavedCards.shared.list(onScreen: Set(Cards.shared.ids)), "rev": SavedCards.shared.rev]))
        case "app.cardRestore":   // …put one back on the desktop
            guard let id = p.str("id") else { done(.failure(.bad("id required"))); return }
            if Cards.shared.restore(saved: id) { done(.success(["ok": true])) }
            else { done(.failure(HandsError(code: "not_found", message: "这张卡片不在了"))) }
        case "app.cardDelete":
            guard let id = p.str("id") else { done(.failure(.bad("id required"))); return }
            SavedCards.shared.remove(id)
            done(.success(["ok": true]))
        case "app.cardRename":
            guard let id = p.str("id") else { done(.failure(.bad("id required"))); return }
            SavedCards.shared.rename(id, p.str("title") ?? "")
            done(.success(["ok": true]))
        case "app.act":   // 设置 › 待机小动作 › 试一下: the desktop orb plays it now
            if let e = PluginActs.entry(p.str("name") ?? "") {   // a plugin's act: its base act, length and prop colour
                Stage.shared.ember.perform(e)
                done(.success([String: Any]()))
                return
            }
            guard let a = Ember.Act(rawValue: p.str("name") ?? "") else { done(.failure(.bad("unknown act"))); return }
            Stage.shared.ember.perform(a, seconds: max(6, Prefs.idleActLength))
            done(.success([String: Any]()))
        case "app.restartCore":
            restartCore?()
            done(.success([String: Any]()))
        case "app.pickFile":
            guard let w = window else { done(.success([String: Any]())); return }
            let panel = NSOpenPanel()
            let any = p.str("kind") == "any"   // the info library takes any files, several at once
            let folder = p.str("kind") == "folder"   // 设置 › 插件 › 开发者 / 导出为插件: one folder
            if !any && !folder { panel.allowedContentTypes = [.audio] }
            panel.allowsMultipleSelection = any
            panel.canChooseDirectories = folder
            panel.canChooseFiles = !folder
            panel.canCreateDirectories = folder
            panel.message = folder ? (p.str("message") ?? "选一个文件夹") : any ? "选要放进信息库的文件或图片（可以多选）" : "选一段清晰的人声 WAV（5–15 秒）"
            panel.beginSheetModal(for: w) { r in
                var out: [String: Any] = [:]
                if r == .OK {
                    out["paths"] = panel.urls.map(\.path)
                    if let path = panel.url?.path { out["path"] = path }
                }
                done(.success(out))
            }
        case "app.voiceRecord":   // 用我自己的声音: start / stop / cancel reading the passage (VoiceRecorder)
            let r = VoiceRecorder.shared
            switch p.str("action") ?? "" {
            case "start":
                r.onLevel = { [weak self] l, t in self?.emit("rec", ["level": l, "t": t]) }
                r.onFinished = { [weak self] clip in self?.emit("rec", clip.merging(["done": true]) { a, _ in a }) }
                r.start { res in done(res.map { $0 as Any }) }
            case "stop": done(r.stop().map { $0 as Any })
            case "cancel": r.cancel(); done(.success([String: Any]()))
            default: done(.failure(.bad("unknown record action")))
            }
        case "app.vaultReveal", "app.vaultCopy":   // 密钥库, from the settings page: Touch ID / password every time
            // The value goes from the Keychain straight to this page (shown for a moment) or the clipboard — never via
            // genie-core, never logged.
            let id = "s_" + (p.str("id") ?? "")
            let title = p.str("title") ?? "这条密钥"
            let copy = method == "app.vaultCopy"
            Vault.reveal(id, reason: copy ? "拷贝「\(title)」" : "查看「\(title)」") { r in
                switch r {
                case .failure(let f): done(.failure(f.hands))
                case .success(let v):
                    if copy { Vault.copy(v, seconds: 30); done(.success(["ok": true, "seconds": 30])) }
                    else { done(.success(["value": v])) }
                }
            }
        case "app.openURL":   // a web page in the default browser (飞书 console, confirmation link); https only
            // https, or Genie's own connector guide on this Mac (http://127.0.0.1 / localhost)
            guard let raw = p.str("url"), let u = URL(string: raw),
                  u.scheme == "https" || (u.scheme == "http" && ["127.0.0.1", "localhost"].contains(u.host ?? "")) else {
                done(.failure(.bad("只能打开 https 链接"))); return
            }
            NSWorkspace.shared.open(u)
            done(.success([String: Any]()))
        case "app.qr":   // 飞书 · 扫码创建机器人: the confirmation link as a QR code (PNG, base64)
            guard let text = p.str("text"), !text.isEmpty, let f = CIFilter(name: "CIQRCodeGenerator") else {
                done(.failure(.bad("没有要做成二维码的内容"))); return
            }
            f.setValue(Data(text.utf8), forKey: "inputMessage")
            f.setValue("M", forKey: "inputCorrectionLevel")
            guard let img = f.outputImage?.transformed(by: CGAffineTransform(scaleX: 10, y: 10)),
                  let cg = CIContext().createCGImage(img, from: img.extent),
                  let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:]) else {
                done(.failure(.bad("二维码没生成出来"))); return
            }
            done(.success(["png": png.base64EncodedString()]))
        case "app.revealPath":   // an info-library file: open it, or show it in Finder
            let path = p.str("path") ?? ""
            guard FileManager.default.fileExists(atPath: path) else { done(.failure(.bad("文件不在了"))); return }
            let u = URL(fileURLWithPath: path)
            if p.bool("open") ?? false { NSWorkspace.shared.open(u) } else { NSWorkspace.shared.activateFileViewerSelecting([u]) }
            done(.success([String: Any]()))
        case "app.captureRegion":   // 截一张图 for the info library: the system's own crosshair, Esc cancels
            let out = FileManager.default.temporaryDirectory.appendingPathComponent("og-shot-\(UUID().uuidString.prefix(8)).png")
            DispatchQueue.global(qos: .userInitiated).async {
                let proc = Process()
                proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
                proc.arguments = ["-i", "-x", out.path]
                do { try proc.run(); proc.waitUntilExit() } catch {}
                onMain {
                    NSApp.activate(ignoringOtherApps: true)
                    let got: [String: Any] = FileManager.default.fileExists(atPath: out.path) ? ["path": out.path] : [:]
                    done(.success(got))
                }
            }
        case "app.confirm":
            guard let w = window else { done(.success(["ok": false])); return }
            let a = NSAlert()
            a.messageText = p.str("title") ?? "确定吗？"
            a.informativeText = p.str("message") ?? ""
            a.addButton(withTitle: p.str("ok") ?? "确定")
            a.addButton(withTitle: "取消")
            if p.bool("danger") ?? false { a.buttons.first?.hasDestructiveAction = true }
            a.beginSheetModal(for: w) { r in done(.success(["ok": r == .alertFirstButtonReturn])) }
        default:
            done(.failure(.bad("unknown method \(method)")))
        }
    }
}

/// The page's top 52 pt is the window's title bar: dragging there moves the window, double-click zooms.
final class SettingsWebView: WKWebView {
    static let titleBarHeight: CGFloat = 52
    override func mouseDown(with e: NSEvent) {
        let p = convert(e.locationInWindow, from: nil)
        let fromTop = isFlipped ? p.y : bounds.height - p.y
        if fromTop < Self.titleBarHeight, let w = window {
            if e.clickCount == 2 { w.performZoom(nil) } else { w.performDrag(with: e) }
            return
        }
        super.mouseDown(with: e)
    }

    /// The settings page has no right-click menu (no Reload, no Inspect Element). A text field you are typing in
    /// keeps the usual Cut / Copy / Paste.
    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        let keep: Set<String> = ["WKMenuItemIdentifierCut", "WKMenuItemIdentifierCopy", "WKMenuItemIdentifierPaste",
                                 "WKMenuItemIdentifierSelectAll", "WKMenuItemIdentifierLookUp", "WKMenuItemIdentifierShareMenu"]
        menu.items.removeAll { !keep.contains($0.identifier?.rawValue ?? "") }
        while menu.items.first?.isSeparatorItem == true { menu.removeItem(at: 0) }
        while menu.items.last?.isSeparatorItem == true { menu.removeItem(at: menu.items.count - 1) }
        super.willOpenMenu(menu, with: event)
    }
    override func menu(for event: NSEvent) -> NSMenu? {
        guard let m = super.menu(for: event) else { return nil }
        willOpenMenu(m, with: event)
        return m.items.isEmpty ? nil : m
    }
}

private final class WeakScript: NSObject, WKScriptMessageHandler {
    weak var target: SettingsWindow?
    init(_ t: SettingsWindow) { target = t }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        target?.userContentController(c, didReceive: m)
    }
}
