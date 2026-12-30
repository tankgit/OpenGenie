import AppKit
import UniformTypeIdentifiers
import WebKit

/// A subscription lasts exactly as long as its window. No log files or web storage.
final class DebugWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    static let shared = DebugWindow()
    private var window: NSWindow?
    private var page: WKWebView?
    private var key = ""
    private var loaded = false
    private var recording = true
    private var audioRecording = true
    private var awaitingFirstBatch = false
    var isOpen: Bool { window != nil }
    private var file: URL { Resources.webDir.appendingPathComponent("debug.html") }

    func show() {
        if window == nil {
            let rect = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1480, height: 920)
            let w = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: min(1480, rect.width - 40), height: min(920, rect.height - 56)),
                styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
            w.isReleasedWhenClosed = false
            w.title = "Genie · 调试台"
            w.minSize = NSSize(width: 1040, height: 620)
            w.appearance = NSAppearance(named: .darkAqua)
            w.delegate = self
            w.isRestorable = false
            if !w.setFrameUsingName("GenieDebug") || !NSScreen.screens.contains(where: { $0.visibleFrame.intersects(w.frame) }) {
                w.center()
            }
            w.setFrameAutosaveName("GenieDebug")
            let config = WKWebViewConfiguration()
            config.websiteDataStore = .nonPersistent()
            config.userContentController.add(self, name: "debug")
            let view = WKWebView(frame: w.contentRect(forFrameRect: w.frame), configuration: config)
            view.navigationDelegate = self
            view.underPageBackgroundColor = NSColor(calibratedWhite: 0.08, alpha: 1)
            w.contentView = view
            window = w
            page = view
            recording = true
            audioRecording = true
            installLogObserver()
            view.loadFileURL(file, allowingReadAccessTo: Resources.webDir)
        }
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        window?.deminiaturize(nil)
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        loaded = false
        Log.setObserver(nil)
        if Bridge.shared.isConnected { Bridge.shared.emit("debug.control", ["key": "", "audio": audioRecording]) }
        key = ""
        page?.configuration.userContentController.removeScriptMessageHandler(forName: "debug")
        page?.navigationDelegate = nil
        page = nil
        window = nil
        DispatchQueue.main.async {
            if !SettingsWindow.shared.isVisible && !self.isOpen { NSApp.setActivationPolicy(.accessory) }
        }
    }

    func connectionChanged() {
        guard loaded else { return }
        let online = Bridge.shared.isConnected
        key = recording && online ? UUID().uuidString : ""
        awaitingFirstBatch = !key.isEmpty
        page?.callAsyncJavaScript(
            "window.traceState(online,recording,audioRecording)",
            arguments: ["online": online, "recording": recording, "audioRecording": audioRecording],
            in: nil, in: .page, completionHandler: nil)
        if online { Bridge.shared.emit("debug.control", ["key": key, "audio": audioRecording]) }
    }

    private func audioChanged() {
        guard loaded else { return }
        let online = Bridge.shared.isConnected
        page?.callAsyncJavaScript(
            "window.traceState(online,recording,audioRecording)",
            arguments: ["online": online, "recording": recording, "audioRecording": audioRecording],
            in: nil, in: .page, completionHandler: nil)
        if online && !key.isEmpty {
            Bridge.shared.emit("debug.control", ["audio": audioRecording, "audioOnly": true])
        }
    }

    private func installLogObserver() {
        Log.setObserver { [weak self] level, message, date in
            guard let self, !message.hasPrefix("debug window:") else { return }
            DispatchQueue.main.async { self.pushAppLog(level: level, message: message, date: date) }
        }
    }

    private func pushAppLog(level: String, message: String, date: Date) {
        guard loaded, recording, !key.isEmpty, let view = page else { return }
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let firstLine = message.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: true).first.map(String.init) ?? trimmed
        let colon = firstLine.firstIndex(of: ":")
        let prefix = colon.map { String(firstLine[..<$0]).trimmingCharacters(in: .whitespaces) } ?? ""
        let module = !prefix.isEmpty && prefix.count <= 36 ? prefix : "App"
        let normalizedLevel = level == "ERROR" ? "error" : level == "WARN" ? "warn" : ""
        let row: [String: Any] = [
            "at": Int(date.timeIntervalSince1970 * 1000),
            "lane": "app",
            "module": module,
            "origin": "log",
            "title": String(firstLine.prefix(140)),
            "preview": String(message.prefix(4000)),
            "level": normalizedLevel,
            "group": "",
            "task": "",
            "ref": "",
            "data": [
                "logger": "OpenGenie.App",
                "level": level,
                "message": String(message.prefix(16000)),
                "source": "App",
            ],
        ]
        view.callAsyncJavaScript("window.traceAppRow(row)", arguments: ["row": row], in: nil, in: .page) { _ in }
    }

    func receive(_ p: [String: Any], done: @escaping () -> Void) {
        guard loaded, !key.isEmpty, p.str("key") == key, let view = page else { done(); return }
        // Use structured arguments. Model text is never evaluated as JavaScript.
        view.callAsyncJavaScript("window.traceBatch(packet)", arguments: ["packet": p], in: nil, in: .page) { [weak self] result in
            if case .failure = result {
                Log.warn("debug window: rendering failed")
            } else if let self, self.awaitingFirstBatch, self.key == p.str("key") {
                self.awaitingFirstBatch = false
                Log.info("debug window: stream connected")
            }
            done()
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === page else { return }
        loaded = true
        connectionChanged()
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        guard webView === page else { return }
        loaded = false
        if Bridge.shared.isConnected { Bridge.shared.emit("debug.control", ["key": "", "audio": audioRecording]) }
        webView.reload()
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        decisionHandler(action.request.url?.standardizedFileURL == file.standardizedFileURL ? .allow : .cancel)
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.webView === page, message.frameInfo.isMainFrame, let body = message.body as? [String: Any] else { return }
        switch body.str("action") {
        case "record":
            recording = body.bool("on") ?? false
            connectionChanged()
        case "audio":
            audioRecording = body.bool("on") ?? true
            audioChanged()
        case "clear":
            if recording { connectionChanged() }
        case "copy":
            guard let text = body.str("text"), !text.isEmpty else { return }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        case "export", "export_zip":
            guard let text = body.str("text"), !text.isEmpty else { return }
            let zip = body.str("action") == "export_zip"
            let repo = Resources.repoDir
            save(title: zip ? "导出完整调试包" : "导出调试日志", type: zip ? .zip : .json,
                 name: "genie-debug-\(Self.timestamp())." + (zip ? "zip" : "json")) {
                let data = Data(text.utf8)
                return zip ? try DebugArchive.convert(.pack, data, repo: repo) : data
            }
        case "save_image":
            guard let base64 = body.str("data"), let mime = body.str("mime") else { return }
            do {
                let (data, type) = try DebugArchive.image(base64, mime: mime)
                save(title: "保存原始截图", type: type,
                     name: "genie-screen-\(Self.timestamp()).\(type.preferredFilenameExtension ?? "jpg")") { data }
            } catch { notice(error.localizedDescription, error: true) }
        case "save_audio":
            guard let text = body.str("data"), let data = Data(base64Encoded: text), !data.isEmpty else { return }
            save(title: "保存 WAV 音频", type: .wav, name: body.str("name") ?? "genie-audio.wav") { data }
        case "import":
            importLog()
        default: break
        }
    }

    private func notice(_ text: String, error: Bool = false, busy: Bool = false) {
        page?.callAsyncJavaScript("window.traceFileNotice(text, error, busy)",
            arguments: ["text": text, "error": error, "busy": busy], in: nil, in: .page, completionHandler: nil)
    }

    private func save(title: String, type: UTType, name: String, data: @escaping () throws -> Data) {
        guard let window, let view = page else { return }
        let panel = NSSavePanel()
        panel.title = title
        panel.nameFieldStringValue = name
        panel.allowedContentTypes = [type]
        panel.canCreateDirectories = true
        if type == .zip || type == .json {
            panel.message = "日志可能包含屏幕截图、对话音频和输入内容。分享前请确认没有敏感信息。"
        }
        panel.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let url = panel.url else { return }
            self?.notice(type == .zip ? "正在打包日志和媒体…" : "正在保存…", busy: true)
            DispatchQueue.global(qos: .userInitiated).async {
                let result = Result { try data().write(to: url, options: .atomic) }
                DispatchQueue.main.async { [weak self, weak view] in
                    guard let self, let view, self.page === view else { return }
                    switch result {
                    case .success: self.notice("已保存 \(url.lastPathComponent)")
                    case .failure(let error): self.notice("保存失败，\(error.localizedDescription)", error: true)
                    }
                }
            }
        }
    }

    private func importLog() {
        guard let window, let view = page else { return }
        let panel = NSOpenPanel()
        panel.title = "导入调试包或日志"
        panel.message = "可直接选择 ZIP 或 JSON。导入成功后会暂停采集并替换当前记录。"
        panel.allowedContentTypes = [.zip, .json]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK, let url = panel.url else { return }
            let repo = Resources.repoDir
            self?.notice("正在读取调试日志…", busy: true)
            DispatchQueue.global(qos: .userInitiated).async {
                let result = Result { try DebugArchive.read(url, repo: repo) }
                DispatchQueue.main.async { [weak self, weak view] in
                    guard let self, let view, self.page === view else { return }
                    switch result {
                    case .success(let text): self.replay(text, in: view)
                    case .failure(let error): self.notice("导入失败，\(error.localizedDescription)", error: true)
                    }
                }
            }
        }
    }

    private func replay(_ text: String, in view: WKWebView) {
        let previousRecording = recording
        recording = false
        connectionChanged()
        // Pass the snapshot as data. Parsing in the page avoids a second native object graph.
        view.callAsyncJavaScript("window.traceImport(JSON.parse(text))", arguments: ["text": text],
                                 in: nil, in: .page) { [weak self, weak view] result in
            guard let self, let view, self.page === view else { return }
            if case .failure = result {
                self.recording = previousRecording
                self.connectionChanged()
                self.notice("导入失败，请检查日志格式和版本。", error: true)
            } else {
                self.notice("已导入调试日志，实时采集已暂停。")
            }
        }
    }

    private static func timestamp() -> String {
        let f = DateFormatter()
        f.dateFormat = "yyyyMMdd-HHmmss"
        return f.string(from: Date())
    }
}
