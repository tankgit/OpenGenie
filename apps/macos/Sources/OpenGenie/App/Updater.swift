import AppKit
import CryptoKit

/// Updates from the latest stable GitHub release.
/// Compares version numbers, and when there is something newer Genie says so itself, in its own voice (Mist.speak: the
/// live voice session says it, never the system TTS): the orb waves, the chips under the subtitle are the buttons,
/// and answering out loud works too. "更新" downloads the dmg, checks its sha256 and Developer ID
/// signature, swaps the app in place and relaunches. A development build (run from a checkout) never overwrites
/// itself there: the release goes into «Applications» and the app restarts from that copy.
final class Updater: NSObject, URLSessionDownloadDelegate {
    static let shared = Updater()
    static let feed = URL(string: "https://api.github.com/repos/tankgit/OpenGenie/releases/latest")!

    typealias Release = GitHubRelease
    enum State: String { case idle, checking, current, available, downloading, ready, installing, failed }

    private(set) var state: State = .idle
    private(set) var latest: Release?
    private(set) var progress: Double = 0
    private(set) var error: String?
    private(set) var checkedAt: Date?
    private var dmg: URL?
    private var timer: Timer?
    private var task: URLSessionDownloadTask?
    private var installAfterDownload = false
    private var tellResult = false
    /// Called on the main thread whenever anything above changes (the settings page listens).
    var onChange: (() -> Void)?

    static let choiceId = "genie-update"

    var currentVersion: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0" }
    var currentBuild: Int { Int(Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "") ?? 0 }
    /// A release build carries genie-core inside the bundle; a development build runs it from the checkout.
    var packaged: Bool { FileManager.default.fileExists(atPath: Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/genie").path) }

    // MARK: Schedule

    func start() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 45) { [weak self] in self?.autoCheck() }
        timer = Timer.scheduledTimer(withTimeInterval: 6 * 3600, repeats: true) { [weak self] _ in self?.autoCheck() }
    }
    private func autoCheck() {
        guard Prefs.autoUpdate, state != .downloading, state != .installing else { return }
        check(manual: false)
    }

    // MARK: Check

    /// `tell`: Genie says the outcome either way (the menu's 检查更新…).
    func check(manual: Bool, tell: Bool = false) {
        guard state != .checking, state != .downloading, state != .installing else { return }
        tellResult = tell
        set(.checking)
        var req = URLRequest(url: Self.feed, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 15)
        req.setValue("OpenGenie/\(currentVersion) (\(currentBuild))", forHTTPHeaderField: "User-Agent")
        URLSession.shared.dataTask(with: req) { [weak self] data, resp, err in
            onMain {
                guard let self else { return }
                self.checkedAt = Date()
                let status = (resp as? HTTPURLResponse)?.statusCode
                if status == 404 {
                    self.latest = nil
                    self.error = nil
                    self.set(.idle)
                    if manual { Mist.shared.speak("GitHub 暂无正式版本。") }
                    return
                }
                guard let data, err == nil, status == 200, let r = Release(data: data) else {
                    self.fail(err?.localizedDescription ?? "未找到可校验的 GitHub 安装包", quiet: !manual)
                    if self.tellResult { Mist.shared.speak("暂时无法检查更新，请稍后重试。") }
                    return
                }
                if self.latest?.sha256 != r.sha256 { self.dmg = nil }
                self.latest = r
                self.error = nil
                if self.isNewer(r) {
                    let fresh = self.state != .available && self.state != .ready
                    self.set(self.dmgReady(for: r) ? .ready : .available)
                    Log.info("update available: \(r.version); running \(self.currentVersion) (\(self.currentBuild))")
                    if self.tellResult { self.announceIfQuiet(force: true) } else if fresh && !manual { self.announceIfQuiet() }
                } else {
                    self.set(.current)
                    if self.tellResult { Stage.shared.ember.play(.nod); Mist.shared.speak("已经是最新版本了（\(self.currentVersion)）。") }
                }
            }
        }.resume()
    }

    func isNewer(_ r: Release) -> Bool {
        return r.version.compare(currentVersion, options: .numeric) == .orderedDescending
    }

    // MARK: Genie tells you

    /// Say it when it won't get in the way: not mid-task, not while talking, not for a version you skipped or snoozed.
    func announceIfQuiet(force: Bool = false, attempt: Int = 0) {
        guard let r = latest, state == .available || state == .ready else { return }
        if !force {
            if Prefs.skippedUpdate == r.version { return }
            if let until = Prefs.remindUpdateAfter, until > Date() { return }
            let busy = Hands.shared.busy || VoiceIO.shared.isSpeaking || Stage.shared.aura.mode != .ambient
            if busy {
                if attempt < 20 { DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in self?.announceIfQuiet(attempt: attempt + 1) } }
                return
            }
        }
        Stage.shared.ember.play(.hello)
        ask("我有新版本了：\(r.version)。要更新吗？")
        // a quiet "later" if nobody answers
        DispatchQueue.main.asyncAfter(deadline: .now() + 40) { Mist.shared.clearChoices(id: Self.choiceId) }
    }

    /// Genie asks in its own voice; the chips under the subtitle are the buttons, and saying one works too.
    private func ask(_ question: String) {
        var items: [[String: Any]] = [["label": "更新", "update": "install", "confirm": true],
                                      ["label": "看看更新了什么", "update": "notes"],
                                      ["label": "稍后", "update": "later"]]
        if latest != nil { items.append(["label": "跳过这个版本", "update": "skip"]) }
        // Spoken answers, tried in this order ("not now" before "yes", so 先不更新 isn't heard as 更新): `phrases`
        // count anywhere in a short answer, `words` only in a bare one (genie-core quick.match_option).
        let options: [[String: Any]] = Self.spokenAnswers.compactMap { key, phrases, words in
            items.first { $0["update"] as? String == key }.map {
                ["label": $0["label"] ?? key, "phrases": phrases, "words": words, "action": $0]
            }
        }
        Mist.shared.speak(question, ask: Self.choiceId, options: options)
        Mist.shared.choices(id: Self.choiceId, items: items, prompt: nil)
    }
    private static let spokenAnswers: [(String, [String], [String])] = [
        ("skip", ["跳过", "别再提", "不要再提", "不用再提", "skip"], ["别提", "不提"]),
        ("notes", ["更新了什么", "更新了啥", "更新内容", "更新说明", "改了什么", "有什么新", "新功能", "什么变化", "what's new"],
                  ["看看", "什么", "啥", "说明", "notes"]),
        ("later", ["稍后", "晚点再", "以后再", "明天再", "下次再", "回头再", "等会再", "待会再", "先不更新", "不更新", "先不用",
                   "not now", "later"],
                  ["不", "等会", "等一下", "待会", "晚点", "以后", "明天", "下次", "回头", "算了", "no"]),
        ("install", [], ["更新", "升级", "安装", "装", "好", "行", "可以", "要", "嗯", "对", "来吧", "update", "yes", "ok", "sure"]),
    ]

    /// A chip under the subtitle was picked (Mist routes `genie-update` choices here, not to genie-core).
    func choice(_ action: [String: Any]) {
        switch action["update"] as? String {
        case "install": install()
        case "notes": showNotes()
        case "later": later()
        case "skip": skip()
        default: break
        }
    }

    func showNotes() {
        guard let r = latest else { return }
        var kv: [[String: Any]] = [["k": "现在", "v": "\(currentVersion) (\(currentBuild))"], ["k": "新版本", "v": r.version]]
        if r.size > 0 { kv.append(["k": "大小", "v": ByteCountFormatter.string(fromByteCount: Int64(r.size), countStyle: .file)]) }
        if !r.pubDate.isEmpty { kv.append(["k": "发布", "v": String(r.pubDate.prefix(10))]) }
        let card: [String: Any] = ["kind": "panel", "title": "OpenGenie \(r.version)", "sigil": "spark", "dock": "stay",
                                   "blocks": [["type": "text", "md": r.notes.isEmpty ? "这一版没有写更新说明。" : r.notes],
                                              ["type": "kv", "items": kv]]]
        _ = Cards.shared.show(id: "genie-update-notes", spec: card, anchor: nil)
        ask("这一版更新了这些。现在更新吗？")
    }

    func later() {
        Prefs.remindUpdateAfter = Date().addingTimeInterval(24 * 3600)
        Mist.shared.clearChoices(id: Self.choiceId)
        Cards.shared.close("genie-update-notes", mode: "dissolve")
        Stage.shared.ember.play(.nod)
        Mist.shared.speak("好，明天再提醒你。")
        onChange?()
    }

    func skip() {
        guard let r = latest else { return }
        Prefs.skippedUpdate = r.version
        Mist.shared.clearChoices(id: Self.choiceId)
        Cards.shared.close("genie-update-notes", mode: "dissolve")
        Stage.shared.ember.play(.nod)
        Mist.shared.speak("好，\(r.version) 就不提了。")
        onChange?()
    }

    // MARK: Download

    func download(thenInstall: Bool = false) {
        guard let r = latest else { return }
        installAfterDownload = thenInstall
        if dmgReady(for: r) { set(.ready); if thenInstall { install() }; return }
        guard state != .downloading else { return }
        progress = 0
        set(.downloading)
        let s = URLSession(configuration: .default, delegate: self, delegateQueue: .main)
        task = s.downloadTask(with: r.url)
        task?.resume()
        Log.info("downloading \(r.url.absoluteString)")
    }

    func cancelDownload() {
        task?.cancel()
        task = nil
        set(latest.map { isNewer($0) } == true ? .available : .idle)
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData _: Int64, totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        let total = totalBytesExpectedToWrite > 0 ? totalBytesExpectedToWrite : Int64(latest?.size ?? 0)
        guard total > 0 else { return }
        let p = Double(totalBytesWritten) / Double(total)
        if Int(p * 100) != Int(progress * 100) {
            progress = p
            onChange?()
            if installAfterDownload { Mist.shared.status("正在下载新版本… \(Int(p * 100))%") }
        }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        guard let r = latest else { return }
        let dir = Self.cacheDir
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dst = dir.appendingPathComponent("OpenGenie-\(r.version).dmg")
        try? FileManager.default.removeItem(at: dst)
        do { try FileManager.default.moveItem(at: location, to: dst) } catch { fail("存不下安装包：\(error.localizedDescription)"); return }
        guard Self.sha256(dst) == r.sha256 else {
            try? FileManager.default.removeItem(at: dst)
            fail("安装包校验没通过（sha256 不一致），已删除")
            return
        }
        dmg = dst
        progress = 1
        set(.ready)
        Mist.shared.status(nil)
        if installAfterDownload { install() }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        session.finishTasksAndInvalidate()
        guard let error, (error as NSError).code != NSURLErrorCancelled else { return }
        fail("下载失败：\(error.localizedDescription)")
    }

    // MARK: Install

    func install() {
        guard let r = latest else { return }
        Mist.shared.clearChoices(id: Self.choiceId)
        Cards.shared.close("genie-update-notes", mode: "dissolve")
        guard dmgReady(for: r), let dmg else {
            Stage.shared.ember.play(.nod)
            Mist.shared.speak("好，我去取新版本。")
            download(thenInstall: true)
            return
        }
        // A packaged app updates itself in place. A development build never overwrites the checkout: the release is
        // installed into «Applications» and we quit, so the new app opens from there (and stays packaged after that).
        guard let target = installTarget() else {
            fail("没有可写入的「应用程序」文件夹")
            NSWorkspace.shared.open(dmg)
            return
        }
        let dev = !packaged
        set(.installing)
        Stage.shared.ember.play(.happy)
        Mist.shared.speak(dev ? "好，装到「应用程序」，马上从那里打开。" : "马上回来。")
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            do {
                let staged = try Self.stage(dmg: dmg)
                if dev { try Self.verifyRelease(staged) } else { try Self.verify(staged, like: target) }
                try Self.swapAndRelaunch(staged: staged, target: target)
                onMain { NSApp.terminate(nil) }
            } catch {
                onMain {
                    self?.fail("装不上：\(error.localizedDescription)")
                    NSWorkspace.shared.open(dmg)   // fall back to a manual drag
                }
            }
        }
    }

    /// Where the new app goes: in place for a packaged app; for a development build, «Applications» — the user's own
    /// one if /Applications isn't writable.
    private func installTarget() -> URL? {
        if packaged { return Bundle.main.bundleURL }
        let fm = FileManager.default
        let system = URL(fileURLWithPath: "/Applications", isDirectory: true)
        if fm.isWritableFile(atPath: system.path) { return system.appendingPathComponent("OpenGenie.app") }
        let user = fm.homeDirectoryForCurrentUser.appendingPathComponent("Applications", isDirectory: true)
        try? fm.createDirectory(at: user, withIntermediateDirectories: true)
        return fm.isWritableFile(atPath: user.path) ? user.appendingPathComponent("OpenGenie.app") : nil
    }

    private static var cacheDir: URL {
        FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("OpenGenie/updates")
    }

    private func dmgReady(for r: Release) -> Bool {
        let p = Self.cacheDir.appendingPathComponent("OpenGenie-\(r.version).dmg")
        guard FileManager.default.fileExists(atPath: p.path) else { return false }
        if dmg != p {
            guard Self.sha256(p) == r.sha256 else { return false }
            dmg = p
        }
        return true
    }

    /// Copy the app out of the dmg into a staging folder.
    private static func stage(dmg: URL) throws -> URL {
        let mount = FileManager.default.temporaryDirectory.appendingPathComponent("og-update-\(UUID().uuidString.prefix(6))")
        try run("/usr/bin/hdiutil", ["attach", dmg.path, "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mount.path])
        defer { _ = try? run("/usr/bin/hdiutil", ["detach", mount.path, "-force"]) }
        let app = mount.appendingPathComponent("OpenGenie.app")
        guard FileManager.default.fileExists(atPath: app.path) else { throw HandsError.bad("安装包里没有 OpenGenie.app") }
        let staged = cacheDir.appendingPathComponent("staged/OpenGenie.app")
        try? FileManager.default.removeItem(at: staged.deletingLastPathComponent())
        try FileManager.default.createDirectory(at: staged.deletingLastPathComponent(), withIntermediateDirectories: true)
        try run("/usr/bin/ditto", [app.path, staged.path])
        return staged
    }

    /// The new app must be validly signed by the same team as this one.
    private static func verify(_ staged: URL, like current: URL) throws {
        try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", staged.path])
        let mine = teamID(current), theirs = teamID(staged)
        guard let theirs, theirs == mine else { throw HandsError.bad("新版本的签名团队对不上（\(theirs ?? "无") ≠ \(mine ?? "无")）") }
    }

    /// A development build has no release-team signature to compare with. The dmg already matched the feed's sha256,
    /// so require the app inside to be a validly signed, notarized release Gatekeeper itself accepts.
    private static func verifyRelease(_ staged: URL) throws {
        try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", staged.path])
        guard teamID(staged) != nil else { throw HandsError.bad("新版本没有开发者签名") }
        try run("/usr/sbin/spctl", ["--assess", "--type", "execute", "-vv", staged.path])
    }

    private static func teamID(_ app: URL) -> String? {
        guard let out = try? run("/usr/bin/codesign", ["-dv", "--verbose=2", app.path]) else { return nil }
        return out.split(separator: "\n").first { $0.hasPrefix("TeamIdentifier=") }.map { String($0.dropFirst("TeamIdentifier=".count)) }
    }

    /// A tiny script waits for us to quit, moves the new app into place (keeping the old one until it succeeds),
    /// relaunches. Works for a first install too (no old app to move aside).
    private static func swapAndRelaunch(staged: URL, target: URL) throws {
        guard FileManager.default.isWritableFile(atPath: target.deletingLastPathComponent().path) else {
            throw HandsError.bad("没有权限写入 \(target.deletingLastPathComponent().path)")
        }
        let pid = ProcessInfo.processInfo.processIdentifier
        let q = { (s: String) in "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
        let script = """
        while kill -0 \(pid) 2>/dev/null; do sleep 0.2; done
        old=\(q(target.path + ".old"))
        rm -rf "$old"
        [ -e \(q(target.path)) ] && mv \(q(target.path)) "$old"
        if mv \(q(staged.path)) \(q(target.path)); then rm -rf "$old"
        else [ -d "$old" ] && [ ! -e \(q(target.path)) ] && mv "$old" \(q(target.path)); fi
        xattr -dr com.apple.quarantine \(q(target.path)) 2>/dev/null
        open \(q(target.path))
        """
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", script]
        try p.run()
        Log.info("update staged; relaunching into \(target.path)")
    }

    @discardableResult
    private static func run(_ tool: String, _ args: [String]) throws -> String {
        let p = Process(), out = Pipe()
        p.executableURL = URL(fileURLWithPath: tool)
        p.arguments = args
        p.standardOutput = out
        p.standardError = out
        try p.run()
        p.waitUntilExit()
        let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        guard p.terminationStatus == 0 else { throw HandsError.bad("\((tool as NSString).lastPathComponent) 失败：\(text.prefix(200))") }
        return text
    }

    private static func sha256(_ file: URL) -> String {
        guard let h = try? FileHandle(forReadingFrom: file) else { return "" }
        defer { try? h.close() }
        var hasher = SHA256()
        while let chunk = try? h.read(upToCount: 1 << 20), !chunk.isEmpty { hasher.update(data: chunk) }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    // MARK: State

    private func set(_ s: State) { state = s; onChange?() }
    private func fail(_ message: String, quiet: Bool = false) {
        error = message
        Log.warn("update: \(message)")
        set(quiet && latest == nil ? .idle : .failed)
        if installAfterDownload { Mist.shared.status(nil); Mist.shared.speak("更新没成功：\(message)") }
        installAfterDownload = false
    }

    func json() -> [String: Any] {
        var d: [String: Any] = ["state": state.rawValue, "current": currentVersion, "build": currentBuild, "packaged": packaged,
                                "auto": Prefs.autoUpdate, "progress": progress]
        if let r = latest {
            d["latest"] = ["version": r.version, "notes": r.notes, "pubDate": r.pubDate, "size": r.size]
            d["skipped"] = Prefs.skippedUpdate == r.version
        }
        if let e = error { d["error"] = e }
        if let c = checkedAt { d["checkedAt"] = c.timeIntervalSince1970 }
        return d
    }
}
