// Compile with the App sources instead of main.swift. Real WebKit + AppKit animations, no Core,
// notifications, clicks or writes to the user's card session. Set OPENGENIE_WEB_DIR to apps/macos/web.
import AppKit
import WebKit

@main
struct CardResize {
    static func main() {
        NSApplication.shared.setActivationPolicy(.prohibited)
        NSApp.finishLaunching()
        let session = FileManager.default.temporaryDirectory.appendingPathComponent("card-\(UUID()).json")
        let cards = Cards(sessionURL: session)
        defer { cards.sessionTimer?.invalidate(); try? FileManager.default.removeItem(at: session) }
        let id = Cards.noticesId
        func wait(_ seconds: Double) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }
        func show(_ count: Int, wide: Bool = false, wake: Bool = true) {
            var blocks: [[String: Any]] = (0..<count).map { i in
                let lines = i == 0 && count == 12 ? 20 : 1
                return ["type": "fold", "id": "n\(count-i)", "title": "测试通知 \(count-i)", "meta": "12:34",
                        "max_height": 280, "open": i == 0, "detach": true,
                        "blocks": [["type": "text", "md": String(repeating: "通知布局测试。\n\n", count: lines)]]]
            }
            blocks.append(["type": "actions", "inline": true, "items": [["label": "全部清掉", "clearAll": true]]])
            let spec: [String: Any] = ["kind": wide ? "canvas" : "panel", "title": "通知布局测试", "sigil": "mail",
                                       "dock": "tuck", "tuck_after": 12, "chips": false, "blocks": blocks,
                                       "style": ["max_height": "62%"], "interactive": false, "position": ["align": "bottom-left"]]
            cards.show(id: id, spec: spec, anchor: nil, wake: wake)
        }
        show(3)
        let p = cards.panels[id]!
        p.level = .normal
        defer { p.orderOut(nil) }
        func js(_ code: String) -> [Int] {
            var result: [Int]?
            p.web.evaluateJavaScript("(() => { \(code) })()") { value, error in
                precondition(error == nil, "\(String(describing: error))")
                result = value as? [Int]
            }
            for _ in 0..<200 where result == nil { wait(0.01) }
            return result!
        }
        func check(_ label: String, visible: Bool = true, scroll: Bool = false) {
            wait(0.55)  // past both the edge slide and the page resize, not just the first size event
            precondition(p.isVisible == visible && cards.docks[id]?.tucked == !visible, label)
            let m = js("""
                const root = document.querySelector('#root'), b = root.querySelector('.blocks');
                b.scrollTop = b.scrollHeight;
                const button = b.querySelector('.actions button').getBoundingClientRect();
                return [root.offsetWidth, root.offsetHeight, innerWidth, innerHeight, b.scrollTop,
                        Math.ceil(button.bottom), Math.ceil(b.getBoundingClientRect().bottom)];
                """)
            let expected = CGSize(width: m[0], height: m[1])
            precondition(p.frame.size == expected && p.web.bounds.size == expected && p.effect.frame.size == expected,
                         "\(label): DOM \(expected) vs panel \(p.frame.size)")
            precondition(m[0] == m[2] && m[1] == m[3] && m[5] <= m[6]+1 && m[6] <= m[3], "\(label): \(m)")
            if scroll { precondition(m[4] > 0, "\(label): list did not scroll") }
            let body = p.cgFrame.insetBy(dx: p.feather, dy: p.feather)
            precondition(NSScreen.screens.contains { Geo.visibleFrame(of: $0).contains(body) }, "\(label): off screen")
            print("\(label): \(m[0]) × \(m[1]), last button bottom \(m[5])")
        }
        for _ in 0..<100 where cards.docks[id] == nil { wait(0.05) }
        check("initial")
        func tuck(_ delay: Double = 0.5) { cards.tuckNow(id, toRight: CommandLine.arguments.contains("--right")); wait(delay) }
        tuck(); show(12); check("grow on pop", scroll: true)
        tuck(); show(3); check("shrink on pop")
        tuck(); show(12, wide: true); check("width and height on pop", scroll: true)
        tuck(0.06); show(3, wake: false); check("quiet while tucking", visible: false)
        show(12, wake: false); check("quiet while tucked", visible: false, scroll: true)
        show(12); check("wake without another size message", scroll: true)
        tuck(0.06); show(3); wait(0.04); show(12, wide: true); wait(0.04); show(4); check("burst during slide")
        tuck(); show(12); wait(0.06)
        _ = js("""
            const r = document.querySelector('.card').getBoundingClientRect();
            const grip = document.querySelector('.rz-se');
            grip.dispatchEvent(new MouseEvent('mousedown', {screenX: r.width, screenY: r.height}));
            window.dispatchEvent(new MouseEvent('mousemove', {screenX: 420, screenY: 310}));
            window.dispatchEvent(new MouseEvent('mouseup'));
            return [1];
            """)
        check("manual drag during slide", scroll: true)
        tuck(); show(12); check("keep user size", scroll: true)
        precondition(p.frame.size == CGSize(width: 448, height: 338))
        p.js("document.querySelector('.rz-se').dispatchEvent(new MouseEvent('dblclick'))")
        check("return to auto", scroll: true)
    }
}
