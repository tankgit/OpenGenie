import AppKit

// Finder launches inherit the bundle default. Explicit overrides (including off) always win.
if Bundle.main.object(forInfoDictionaryKey: "OpenGenieLivePilot") as? Bool == true,
   getenv("GENIE_SKYDIVE") == nil {
    setenv("GENIE_SKYDIVE", "1,planner", 0)
    setenv("GENIE_SKYDIVE_MODE", "peer_fast", 0)
    setenv("GENIE_SKYDIVE_ENGINE", "livepilot", 0)
}

let args = CommandLine.arguments
if let i = args.firstIndex(of: "--render-orb") {
    SelfTest.renderOrb(to: URL(fileURLWithPath: i + 1 < args.count ? args[i + 1] : "/tmp/opengenie-orb"))
    exit(0)
}
if let i = args.firstIndex(of: "--render-stack") {
    exit(SelfTest.renderStack(to: URL(fileURLWithPath: i + 1 < args.count ? args[i + 1] : "/tmp/opengenie-stack")) ? 0 : 1)
}
if args.contains("--live-test") {
    exit(SelfTest.liveSources() ? 0 : 1)
}
if args.contains("--saved-cards-test") {
    exit(SelfTest.savedCards() ? 0 : 1)
}
if let i = args.firstIndex(of: "--render-test") {
    let dir = URL(fileURLWithPath: i + 1 < args.count ? args[i + 1] : "/tmp/opengenie-render")
    SelfTest.renderScenes(to: dir)
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
