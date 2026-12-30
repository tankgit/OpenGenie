// Compile with the App sources in place of main.swift. No bridge or audio device.
import AppKit
import WebKit

@main
struct VoiceRetry {
    static func main() {
        NSApplication.shared.setActivationPolicy(.prohibited)
        let mist = Mist.shared
        func wait(_ seconds: Double) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }
        func show(_ text: String, retry: Bool = true) {
            var params = ["text": text]
            if retry { params["source"] = "voice.connection" }
            Router.handle("ui.status", params) { response in
                if case .failure = response { fatalError("status rejected") }
            }
        }
        show("retry")
        guard let p = NSApp.windows.compactMap({ $0 as? GlassPanel }).first else { fatalError("missing status panel") }
        p.level = .normal
        p.orderBack(nil)
        defer { p.orderOut(nil) }
        func statusText() -> String {
            var text: String?
            p.web.evaluateJavaScript("document.querySelector('.status-text')?.textContent || ''") { value, _ in
                text = value as? String
            }
            for _ in 0..<100 where text == nil { wait(0.01) }
            return text ?? "web unavailable"
        }
        wait(1.2)
        precondition(mist.showingVoiceRetry && statusText() == "retry")
        show("")
        wait(1)
        precondition(!mist.showingVoiceRetry && statusText().isEmpty && !p.isVisible)
        show("retry")
        show("task", retry: false)
        show("")
        show("retry")
        wait(0.2)
        precondition(!mist.showingVoiceRetry && statusText() == "task")
        show("", retry: false)
        mist.beginOperation("task")
        show("retry")
        precondition(!mist.showingVoiceRetry)
        mist.finishOperation("task")
        mist.choices(id: "q", items: [["label":"ok"]], prompt: "question")
        show("retry")
        show("")
        precondition(!mist.showingVoiceRetry && mist.chipsId == "q")
        mist.clearChoices(id: "q")
        show("retry")
        wait(0.25)
        precondition(mist.showingVoiceRetry && statusText() == "retry")
        wait(7)
        precondition(!mist.showingVoiceRetry && statusText().isEmpty && !p.isVisible)
        print("PASS: retry removal, real WebKit eviction, task and question protection, timeout")
    }
}
