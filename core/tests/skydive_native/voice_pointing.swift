// Compile with the App sources in place of main.swift. Simulated hits, no input or AX permissions.
import AppKit

@main
struct VoicePointingTest {
    static func main() {
        NSApplication.shared.setActivationPolicy(.prohibited)
        let rect = CGRect(x: -9000, y: -9000, width: 80, height: 40)
        let a = Referent(target: .window(91), rect: rect, kind: "window", label: "B.pdf",
                         info: ["win": 91, "app": "Preview", "title": "B.pdf"])
        let b = Referent(target: .element("el_3"), rect: rect.offsetBy(dx: -100, dy: 0), kind: "element", label: "A",
                         info: ["role": "AXTextArea", "value": "entire document", "selection": "just this",
                                "window": ["win": 4, "app": "TextEdit"]])
        var hit = a
        let pointing = Pointing { _ in hit }
        func names() -> [String] { pointing.voiceReferents().map(\.label) }
        func wait(_ seconds: Double) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }
        precondition(names().isEmpty)  // incidental hover never probes
        pointing.hold(true)
        for _ in 0..<100 where pointing.current == nil { wait(0.01) }
        precondition(names() == ["B.pdf"])
        pointing.hold(false)
        precondition(names() == ["B.pdf"])
        precondition(pointing.voiceReferents(now: CACurrentMediaTime() + 2).isEmpty)
        pointing.addCurrent()
        pointing.addCurrent()
        hit = b
        pointing.addCurrent()
        hit = a
        precondition(names() == ["B.pdf", "A"])
        let wire = pointing.voiceReferents().map(\.voiceJSON)
        precondition(JSONSerialization.isValidJSONObject(wire))
        precondition(wire[0].dict("target")?.int("win") == 91)
        let info = wire[1].dict("info")!
        precondition(info.int("win") == 4 && info.str("selection") == "just this" && info["value"] == nil)
        var secure = b
        secure.info["subrole"] = "AXSecureTextField"
        precondition(secure.voiceJSON.dict("info")?["selection"] == nil && secure.voiceJSON.str("label") == "安全输入框")
        let revision = pointing.cancelRevision
        pointing.cancelPicks()
        precondition(names().isEmpty && pointing.cancelRevision != revision)
        pointing.lock([b, a])
        precondition(names() == ["A", "B.pdf"])
        pointing.clearLocked(after: 0.02)
        pointing.lock([a])
        wait(0.05)
        precondition(names() == ["B.pdf"])
        pointing.clearLocked(after: 0.02)
        wait(0.05)
        precondition(names().isEmpty)
        print("PASS: single, release grace, ordered picks, dedup, cancel, lock, safe AX payload, delayed cleanup")
    }
}
