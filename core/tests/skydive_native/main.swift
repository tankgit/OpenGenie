import AppKit
import ApplicationServices
// Our child owns an invisible, mouse-transparent, non-activating window. Never target any existing app.
if CommandLine.arguments.contains("--probe") {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let w = NSWindow(contentRect: NSRect(x:0,y:0,width:320,height:140), styleMask:[.titled], backing:.buffered, defer:false)
    w.alphaValue = 0; w.ignoresMouseEvents = true
    let button = NSButton(checkboxWithTitle:"Test",target:nil,action:nil)
    button.frame = NSRect(x:10,y:80,width:160,height:32)
    let f = NSTextField(frame:NSRect(x:10,y:10,width:240,height:30))
    w.contentView?.addSubview(f); w.contentView?.addSubview(button)
    w.makeKeyAndOrderFront(nil);w.makeFirstResponder(f)
    DispatchQueue.main.asyncAfter(deadline:.now()+12){ app.terminate(nil) }
    app.run();exit(0)
}
func run() throws {
    guard AX.trusted else { print("AX unavailable; no permission requested");return }
    let pid0 = NSWorkspace.shared.frontmostApplication?.processIdentifier, cursor = Synth.cursor
    let proc = Process(); proc.executableURL = URL(fileURLWithPath:CommandLine.arguments[0]); proc.arguments = ["--probe"]
    try proc.run();defer { if proc.isRunning { proc.terminate() } }
    Thread.sleep(forTimeInterval:0.75)
    let pid = proc.processIdentifier
    let wins = AX.windows(pid:pid)
    let children = wins.flatMap {AX.children($0)}
    guard let button = children.first(where:{ AX.string($0,kAXRoleAttribute)=="AXCheckBox" }),
          let field = children.first(where:{ AX.string($0,kAXRoleAttribute)=="AXTextField" }) else {print("no controls",children.count); return}
    let b = AXRegistry.shared.register(button), f = AXRegistry.shared.register(field)
    func perform(_ m:String,_ p:[String:Any]) {
        let t = Date()
        do {print(m,try BackgroundHands.run("act.skydive."+m,p,check:{}),Int(Date().timeIntervalSince(t)*1000),"ms")} catch {print(m,error)}
    }
    perform("press",["target":["el":b]])
    print("checkbox", AX.string(button,kAXValueAttribute) ?? "nil")
    perform("set_value",["target":["el":f],"text":"abc"])
    perform("type",["target":["el":f],"text":"中文"])
    print("field",AX.string(field,kAXValueAttribute) ?? "nil")
    perform("key",["pid":Int(pid),"combo":"cmd+a"])
    print("selected",AX.string(field,kAXSelectedTextAttribute) ?? "nil")
    try BackgroundHands.post(pid,code:0,flags:[],text:"xyz")
    Thread.sleep(forTimeInterval:0.15)
    print("unicode",AX.string(field,kAXValueAttribute) ?? "nil", "frontSame",pid0 == NSWorkspace.shared.frontmostApplication?.processIdentifier,"cursorSame",cursor == Synth.cursor)
}
try run()
