// Build with swiftc apps/macos/Sources/OpenGenie/App/DebugArchive.swift apps/macos/tests/debug-archive-webkit.swift -o /tmp/debug-roundtrip
// Run from the repository root with the optional path to the packaged debug.html.
import AppKit
import WebKit

@main
final class RoundTrip: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    let repo = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    var html: URL { URL(fileURLWithPath: CommandLine.arguments.dropFirst().first ?? "apps/macos/web/debug.html") }
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    var window: NSWindow!
    var script = ""
    var replay: String?
    var saved = [Data]()
    var exported: Data?
    var stageFinished = false
    static func main() throws {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let driver = RoundTrip()
        driver.script = try String(contentsOf: driver.repo.appendingPathComponent("apps/macos/tests/debug-archive-webkit.js"), encoding: .utf8)
        try FileManager.default.createDirectory(at: driver.directory, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        driver.load()
        DispatchQueue.main.asyncAfter(deadline: .now() + 45) { driver.fail("timeout") }
        app.run()
    }
    func fail(_ message: String) -> Never {
        try? FileManager.default.removeItem(at: directory)
        print("FAILED: \(message)"); exit(1)
    }
    func load() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.add(self, name: "debug")
        let view = WKWebView(frame: NSRect(x: 0, y: 0, width: replay == nil ? 1400 : 1040, height: 800), configuration: config)
        window?.orderOut(nil)
        window = NSWindow(contentRect: view.frame, styleMask: .borderless, backing: .buffered, defer: false)
        window.ignoresMouseEvents = true
        window.alphaValue = 0
        window.contentView = view
        window.orderBack(nil)
        view.navigationDelegate = self
        view.loadFileURL(html, allowingReadAccessTo: html.deletingLastPathComponent())
    }
    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        view.callAsyncJavaScript(script, arguments: ["snapshot": replay ?? ""], in: nil, in: .page) { result in
            switch result {
            case .success(let report):
                print(report)
                self.stageFinished = true
                self.advance()
            case .failure(let e): self.fail(e.localizedDescription + " " + ((e as NSError).userInfo["WKJavaScriptExceptionMessage"] as? String ?? ""))
            }
        }
    }
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String:Any], let action = body["action"] as? String else { fail("invalid message") }
        do {
            switch action {
            case "save_image":
                let (bytes, type) = try DebugArchive.image(body["data"] as! String, mime: body["mime"] as! String)
                guard type == .jpeg else { fail("wrong type") }
                let file = directory.appendingPathComponent("image.jpg")
                try bytes.write(to: file, options: .atomic)
                saved.append(try Data(contentsOf: file))
            case "export_zip": exported = Data((body["text"] as! String).utf8)
            case "export":
                let obj = try JSONSerialization.jsonObject(with: Data((body["text"] as! String).utf8)) as! NSDictionary
                guard obj["rows"] as? NSArray != nil, (obj["rows"] as! NSArray).count == 4000 else { fail("rolling JSON") }
            case "clear": break
            default: fail("unexpected action \(action)")
            }
            advance()
        } catch { fail(error.localizedDescription) }
    }
    func advance() {
        guard stageFinished, let exported else { return }
        do {
            if replay != nil {
                guard saved.count == 2 else { return }
                guard saved.first == saved.last else { fail("image bytes changed after import") }
                try FileManager.default.removeItem(at: directory)
                print("PASS: independent WKWebViews, ZIP, JSON, original image save, WAV playback data, full history")
                exit(0)
            }
            guard saved.count == 1 else { return }
            stageFinished = false
            let file = directory.appendingPathComponent("capture.zip")
            let archive = try DebugArchive.convert(.pack, exported, repo: repo)
            try archive.write(to: file, options: .atomic)
            let text = try DebugArchive.read(file, repo: repo)
            let original = try JSONSerialization.jsonObject(with: exported) as! NSDictionary
            let restored = try JSONSerialization.jsonObject(with: Data(text.utf8)) as! NSDictionary
            guard original.isEqual(restored) else { fail("JSON mismatch") }
            print("ZIP bytes: \(archive.count), JSON bytes: \(exported.count)")
            replay = text
            load()
        } catch { fail(error.localizedDescription) }
    }
}
