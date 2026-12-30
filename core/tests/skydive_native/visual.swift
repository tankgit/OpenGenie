// A public, randomly labelled test surface. Never takes focus or sends input.
import AppKit

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
guard let screen = NSScreen.screens.first(where: { $0.frame.contains(NSEvent.mouseLocation) }),
      CommandLine.arguments.count == 2 else { exit(1) }
let rect = screen.visibleFrame.insetBy(dx: screen.frame.width * 0.045, dy: screen.frame.height * 0.075)
let panel = NSPanel(contentRect: rect, styleMask: [.borderless, .nonactivatingPanel],
                    backing: .buffered, defer: false)
panel.setFrame(rect, display: false)
panel.level = .floating
panel.ignoresMouseEvents = true
panel.hidesOnDeactivate = false
panel.backgroundColor = .white
panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
let view = panel.contentView!
func label(_ text: String, at fraction: CGFloat, size: CGFloat, color: NSColor) {
    let v = NSTextField(labelWithString: text)
    v.font = .systemFont(ofSize: size, weight: .bold)
    v.textColor = color
    v.sizeToFit()
    v.frame.origin = NSPoint(x: (view.bounds.width - v.frame.width) / 2,
                             y: view.bounds.height * fraction - v.frame.height / 2)
    view.addSubview(v)
}
label("视觉问答测试   ·   移动鼠标退出", at: 0.88, size: 20, color: .darkGray)
label(CommandLine.arguments[1], at: 0.5, size: min(rect.width / 5.5, rect.height * 0.38), color: .systemBlue)
panel.orderFrontRegardless()
let start = ProcessInfo.processInfo.systemUptime
Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { _ in
    let elapsed = ProcessInfo.processInfo.systemUptime - start
    let inputs: [CGEventType] = [.mouseMoved, .leftMouseDown, .rightMouseDown, .scrollWheel, .keyDown]
    if elapsed > 38 || inputs.contains(where: {
        CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: $0) < elapsed
    }) { exit(0) }
}
print("ready")
fflush(stdout)
app.run()
