// Opt-in Finder integration test. Run the compiled binary with --live-fixture.
// Operates on a fresh temporary directory only. No global input, audio, or model calls.
import AppKit
import ApplicationServices

@main
struct ScrollProbe {
    struct ProbeError: Error { let reason: String }

    static func require(_ ok: Bool, _ reason: String) throws {
        if !ok { throw ProbeError(reason: reason) }
    }

    static func toolbarButton(_ element: AXUIElement, labels: Set<String>) -> AXUIElement? {
        if AX.string(element, kAXRoleAttribute) == kAXRadioButtonRole,
           labels.contains(AX.string(element, kAXDescriptionAttribute) ?? "") { return element }
        for child in AX.children(element) {
            if let found = toolbarButton(child, labels: labels) { return found }
        }
        return nil
    }

    static func main() {
        do { try run() }
        catch { print("Failed", error); exit(1) }
    }

    static func run() throws {
        if CommandLine.arguments.dropFirst() == ["--edge-test"] {
            try require(ScrollEvidence.atLimit(0.999825, delta: -500, travel: 739), "near bottom")
            try require(ScrollEvidence.atLimit(0.000175, delta: 500, travel: 739), "near top")
            try require(!ScrollEvidence.atLimit(0.999825, delta: -500, travel: 100000), "long list still scrolls")
            try require(!ScrollEvidence.atLimit(0.999825, delta: 500, travel: 739), "wrong direction")
            try require(!ScrollEvidence.atLimit(0.999825, delta: -500, travel: nil), "unknown travel")
            try require(ScrollEvidence.atLimit(1, delta: -500, travel: nil), "exact bottom")
            print("Scroll limits 6/6")
            return
        }
        try require(CommandLine.arguments.dropFirst() == ["--live-fixture"], "requires --live-fixture")
        try require(AX.trusted, "no accessibility permission")
        let fm = FileManager.default
        let title = "GenieScroll-" + UUID().uuidString.prefix(10)
        let dir = fm.temporaryDirectory.appendingPathComponent(title)
        try fm.createDirectory(at: dir, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: dir) }
        let expected = Set((1...120).map { String(format: "fixture-%03d", $0) })
        for name in expected {
            try Data().write(to: dir.appendingPathComponent(name + ".txt"))
        }
        let ws = NSWorkspace.shared
        let front = ws.frontmostApplication?.processIdentifier
        let pointer = CGEvent(source: nil)?.location
        guard let finder = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.finder").first else {
            throw ProbeError(reason: "Finder unavailable")
        }
        let open = Process()
        open.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        open.arguments = ["-g", dir.path]
        try open.run(); open.waitUntilExit()
        var fixture: AXUIElement?
        for _ in 0..<30 {
            fixture = AX.windows(pid: finder.processIdentifier).first { AX.string($0, kAXTitleAttribute) == title }
            if fixture != nil { break }
            Thread.sleep(forTimeInterval: 0.1)
        }
        guard let window = fixture else { throw ProbeError(reason: "test window not found") }
        defer {
            if AX.string(window, kAXTitleAttribute) == title, let close = AX.element(window, kAXCloseButtonAttribute) {
                _ = AX.perform(close, kAXPressAction)
            }
        }
        func validate() throws {
            try require(AX.string(window, kAXTitleAttribute) == title, "test window changed")
            try require(front == ws.frontmostApplication?.processIdentifier, "front application changed")
            try require(pointer == CGEvent(source: nil)?.location, "pointer moved")
        }
        Thread.sleep(forTimeInterval: 0.45)
        guard let toolbar = AX.children(window).first(where: { AX.string($0, kAXRoleAttribute) == kAXToolbarRole })
        else { throw ProbeError(reason: "Finder toolbar missing") }
        let modes: [(String, Set<String>)] = [("ListView", ["list view", "列表视图", "列表"]),
                                            ("ColumnView", ["column view", "分栏视图", "分栏"]),
                                            ("IconView", ["icon view", "图标视图", "图标"])]
        for (name, labels) in modes {
            try validate()
            guard let button = toolbarButton(toolbar, labels: labels), AX.perform(button, kAXPressAction) else {
                throw ProbeError(reason: "view switch unavailable: " + name)
            }
            Thread.sleep(forTimeInterval: 0.35)
            let file = try FinderScroll.locate(in: window)
            try require(file.view == name, "unexpected file view")
            let sidebar = AX.children(window).first(where: { AX.string($0, kAXRoleAttribute) == kAXSplitGroupRole })
                .flatMap { AX.children($0).first(where: { AX.string($0, kAXRoleAttribute) == kAXScrollAreaRole }) }
                .flatMap { AX.element($0, kAXVerticalScrollBarAttribute) }
            let side = sidebar.flatMap { AX.string($0, kAXValueAttribute) }
            func names() throws -> Set<String> {
                guard let rect = AX.frame(file.area) else { throw ProbeError(reason: "lost viewport") }
                let rows = AX.tree(file.content, maxNodes: 300, viewport: rect)
                let names = Set(rows.compactMap { line in
                    line.range(of: "fixture-[0-9]+", options: .regularExpression).map { String(line[$0]) }
                })
                try require(!names.isEmpty, "no visible fixture filenames")
                return names
            }
            let start = try names()
            // A row can acquire a valid global coordinate on the display above
            // this one while the handle continues to exist in the full AX tree.
            var first: (String, AXUIElement, ScrollEvidence)?
            if name == "ListView" {
                guard let clip = AX.viewport(of: window),
                      let row = AX.tree(window, maxNodes: 300, viewport: clip).first(where: { $0.contains("fixture-") }),
                      let token = row.split(separator: "]").first,
                      let item = AXRegistry.shared.get(String(token.dropFirst())),
                      let rect = AX.frame(item), AX.viewport(of: item)?.contains(rect.center) == true,
                      let probe = ScrollEvidence.find(at: item, vertical: true), probe.receipt(-400) == nil
                else { throw ProbeError(reason: "could not locate a visible row") }
                first = (String(token) + "]", item, probe)
            }
            let down = try file.scroll(dy: -400, validate: validate)
            if let (token, item, probe) = first {
                guard let current = AX.frame(item), let clip = AX.viewport(of: item),
                      !clip.contains(current.center),
                      !AX.tree(window, maxNodes: 300, viewport: AX.viewport(of: window)).contains(where: { $0.hasPrefix(token) }),
                      probe.receipt(-400) != nil, probe.receipt(400) == nil
                else { throw ProbeError(reason: "stale row or incorrect movement evidence") }
                print("Stale row excluded, correct direction verified for generic AX scroller")
            }
            let page = try names()
            try require(start != page && !start.isDisjoint(with: page), "page did not change with overlap")
            let up = try file.scroll(dy: 400, validate: validate)
            try require(try names() == start && up.top, "did not return to the first page")
            do {
                _ = try file.scroll(dy: 400, validate: validate)
                throw ProbeError(reason: "false success at top")
            } catch FinderScroll.Failure.top {}
            var seen = start, pages = 1
            for _ in 0..<30 {
                let move = try file.scroll(dy: -400, validate: validate)
                seen.formUnion(try names())
                pages += 1
                if move.bottom { break }
            }
            try require(seen == expected, "lost items during scan - saw \(seen.count) of \(expected.count)")
            do {
                _ = try file.scroll(dy: -400, validate: validate)
                throw ProbeError(reason: "false success at bottom")
            } catch FinderScroll.Failure.bottom {}
            try validate()
            try require(sidebar.flatMap { AX.string($0, kAXValueAttribute) } == side, "sidebar moved")
            print(name, "down/up", down.contentDY, up.contentDY, "pages", pages, "unique", seen.count,
                  "edges blocked, cursor and foreground unchanged, sidebar", side == nil ? "hidden" : "unchanged")
        }
    }
}
