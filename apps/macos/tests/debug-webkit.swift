// Run with `swift apps/macos/tests/debug-webkit.swift [path/to/debug.html]` on macOS.
// Test the packaged page with its actual CSP in an isolated, nonpersistent web view.
import AppKit
import WebKit

let tests = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let html = CommandLine.arguments.dropFirst().first.map { URL(fileURLWithPath: $0) }
    ?? tests.deletingLastPathComponent().appendingPathComponent("web/debug.html")
let script = try String(contentsOf: tests.appendingPathComponent("debug-webkit.js"), encoding: .utf8)
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)

final class DebugTest: NSObject, WKNavigationDelegate {
    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        view.callAsyncJavaScript(script, arguments: [:], in: nil, in: .page) { result in
            switch result {
            case .success(let report): print(report); exit(0)
            case .failure(let error): print(error); exit(1)
            }
        }
    }
}
let driver = DebugTest()
let config = WKWebViewConfiguration()
config.websiteDataStore = .nonPersistent()
let view = WKWebView(frame: NSRect(x: 0, y: 0, width: 1400, height: 850), configuration: config)
let window = NSWindow(contentRect: view.frame, styleMask: .borderless, backing: .buffered, defer: false)
window.ignoresMouseEvents = true
window.alphaValue = 0
window.contentView = view
window.orderBack(nil)
view.navigationDelegate = driver
view.loadFileURL(html, allowingReadAccessTo: html.deletingLastPathComponent())
DispatchQueue.main.asyncAfter(deadline: .now() + 20) { print("Debug WebKit test timed out"); exit(2) }
app.run()
