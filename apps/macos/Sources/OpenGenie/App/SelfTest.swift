import AppKit
import WebKit

/// Self-checks that run without permissions or a visible display.
enum SelfTest {
    /// Renders aura + dust scenes offscreen to PNG files (verifies shaders, formations, glyphs).
    static func renderScenes(to dir: URL) {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let display = DisplayInfo(frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
                                  notch: SIMD4(656, 856, 32, 9), cornerRadius: 10, scale: 2)
        let aura = Aura()
        let dust = DustField(capacity: 1600)
        let win = CGRect(x: 260, y: 190, width: 720, height: 460)
        let button = CGRect(x: 1180, y: 690, width: 96, height: 30)
        // Ember under the notch.
        let ember = PixelArt.ember.points(origin: CGPoint(x: 756 - 10, y: 32 + 12 - 10), cell: 4)
        dust.set("ember", points: ember, size: 3.2, spawnInPlace: true)
        // Framed window with number, marching outline.
        dust.set("frame", points: Shapes.reticle(win), hue: Hue.tide, size: 4.8)
        dust.set("num", points: Shapes.text("1", at: CGPoint(x: win.minX - 4, y: win.minY - 6 - 21 - 12), cell: 3), hue: Hue.tide, size: 2.8)
        dust.set("outline", points: Shapes.outline(win.insetBy(dx: -6, dy: -6), spacing: 18), hue: Hue.tide, size: 2.4) { f, age in
            let n = CGFloat(f.bright.count)
            for i in f.bright.indices {
                var w = (CGFloat(i) / n - CGFloat(age) * 0.18).truncatingRemainder(dividingBy: 1); if w < 0 { w += 1 }
                f.bright[i] = pow(max(0, sin(w * .pi * 2)), 8) * 0.9
            }
        }
        // Element reticle + arrow + ghost hand.
        dust.set("el", points: Shapes.reticle(button, arm: 10, offset: 3, spacing: 4), hue: Hue.ion, size: 3)
        dust.set("arrow", points: PixelArt.chevronDown.points(origin: CGPoint(x: button.midX - 14, y: button.minY - 10 - 16), cell: 4), size: 3.4)
        dust.set("hand", points: PixelArt.cursor.points(origin: CGPoint(x: button.midX - 1.5, y: button.midY - 1.5), cell: 3), hue: Hue.tide, size: 2.6)
        // Keycap + glyphs.
        var kc: [CGPoint] = [], kb: [CGPoint] = []
        var x: CGFloat = 1040
        for t in Keycaps.symbols(for: "cmd+shift+t") {
            let b = PixelFont.bitmap(for: t); let sz = b.size(cell: 3)
            let box = CGRect(x: x, y: 300, width: max(sz.width + 16, 34), height: sz.height + 16)
            kc += b.points(origin: CGPoint(x: Geo.snap(box.midX - sz.width / 2, 1), y: Geo.snap(box.midY - sz.height / 2, 1)), cell: 3)
            kb += Shapes.outline(box, spacing: 6)
            x = box.maxX + 6
        }
        dust.set("keycap", points: kc, hue: Hue.ember, size: 2.8)
        dust.set("keycapb", points: kb, hue: Hue.ember, size: 1.8)
        dust.set("text", points: Shapes.text("GENIE ✓ 42", at: CGPoint(x: 1040, y: 400), cell: 4), hue: Hue.orchid, size: 3.6)
        dust.set("underline", points: Shapes.underline(CGRect(x: 1040, y: 430, width: 200, height: 0)), hue: Hue.ion, size: 3)

        aura.mode = .engaged
        aura.setLobe("voice", at: CGPoint(x: 756, y: 982), strength: 0.6, radius: 260)
        var t: CFTimeInterval = 0
        let dt: CGFloat = 1.0 / 120
        func advance(_ seconds: Double) {
            for _ in 0..<Int(seconds * 120) { t += Double(dt); aura.step(dt: dt); dust.step(dt: dt, now: t) }
        }
        func save(_ name: String, bg: (Double, Double, Double)) {
            var display = display
            display.ink = bg.0 > 0.6 ? 1 : 0
            guard let img = OffscreenRender.render(display: display, aura: aura, dust: dust, time: t, background: bg) else {
                Log.error("render failed for \(name)"); return
            }
            let rep = NSBitmapImageRep(cgImage: img)
            let url = dir.appendingPathComponent(name)
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            Log.info("wrote \(url.path)")
        }
        advance(0.16)
        save("01-in-flight.png", bg: (0.13, 0.14, 0.17))
        advance(1.6)
        save("02-settled-dark.png", bg: (0.13, 0.14, 0.17))
        save("03-settled-light.png", bg: (0.93, 0.93, 0.95))
        aura.mode = .thinking
        advance(1.0)
        save("04-thinking.png", bg: (0.13, 0.14, 0.17))
        dust.releaseAll(except: Ember.keys)
        aura.mode = .ambient
        aura.removeLobe("voice")
        advance(0.3)
        save("05-releasing.png", bg: (0.13, 0.14, 0.17))
        advance(2.0)
        save("06-ambient.png", bg: (0.13, 0.14, 0.17))
    }

    /// The real orb (Ember) in each of its states, rendered offscreen and cropped around it: one PNG per state, and a
    /// contact sheet `orb-sheet.png` with all of them side by side.
    /// The edge stack of tucked cards (Glass/EdgeStack.swift): a render of how it looks, and its geometry checked —
    /// which card a point on the stack wakes, and that each card pops out level with its own tab. Offscreen, no windows.
    static func renderStack(to dir: URL) -> Bool {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let blue = NSColor(calibratedRed: 0.49, green: 0.55, blue: 1.0, alpha: 1)
        let ok = NSColor(calibratedRed: 0.37, green: 0.90, blue: 0.78, alpha: 1)
        let warn = NSColor(calibratedRed: 1.0, green: 0.71, blue: 0.54, alpha: 1)
        let size = CGSize(width: 120, height: 300)
        let sets: [(String, [NSColor], Int?)] = [
            ("1-one", [blue], nil), ("2-four", [blue, ok, blue, warn], nil),
            ("3-four-second-out", [blue, ok, blue, warn], 1), ("4-four-front-out", [blue, ok, blue, warn], 3),
        ]
        var all = true
        for (name, colors, out) in sets {
            let v = EdgeStack.preview(size: size, colors: colors, out: out)
            v.appearance = NSAppearance(named: .darkAqua)
            v.layoutSubtreeIfNeeded()
            guard let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { all = false; continue }
            v.cacheDisplay(in: v.bounds, to: rep)
            let url = dir.appendingPathComponent("stack-\(name).png")
            try? rep.representation(using: .png, properties: [:])?.write(to: url)
            print("wrote \(url.path)")
        }
        // geometry: a 1440×900 display, right edge, five cards
        let vis = CGRect(x: 0, y: 38, width: 1440, height: 820)
        let l = StackLayout(edgeX: 1440, toRight: true, vis: vis, anchorTop: 120, count: 5)
        func check(_ c: Bool, _ what: String) { print(c ? "  ✓ \(what)" : "  ✗ \(what)"); all = all && c }
        let x = 1440 - StackLayout.width / 2
        let swept = stride(from: l.top + 2, to: l.top + l.height - 1, by: 3).compactMap { l.slot(at: CGPoint(x: x, y: $0)) }
        check(swept.first == 0 && swept.last == 4, "sweeping top → bottom wakes the first card first and the front one last")
        check(zip(swept, swept.dropFirst()).allSatisfy { $1 == $0 || $1 == $0 + 1 }, "…one after another, none skipped: \(Array(Set(swept)).sorted())")
        check((0..<5).allSatisfy { l.band($0).height >= 20 }, "every band is at least 20 pt tall (easy to land on)")
        check(l.slot(at: CGPoint(x: 1440 - 40, y: l.top + 10)) == nil, "40 pt in from the edge is not on the stack")
        let card = CGSize(width: 380 + 28, height: 260 + 28)
        let mids = (0..<5).map { l.cardOrigin($0, size: card, feather: 14).y + card.height / 2 }
        check(zip(mids, (0..<5).map { l.band($0).midY }).allSatisfy { abs($0 - $1) < 0.5 }, "each card pops out centred on its own tab")
        let o = l.cardOrigin(2, size: card, feather: 14)
        check(o.x + card.width - 14 <= 1440 - StackLayout.outWidth - 4, "…beside the stack, not over it")
        let many = StackLayout(edgeX: 1440, toRight: true, vis: vis, anchorTop: 700, count: 30)
        check(many.top >= vis.minY + 8 && many.top + many.height <= vis.maxY - 8 + 0.5, "thirty cards still fit on the display (the stack tightens and moves up)")
        let left = StackLayout(edgeX: 0, toRight: false, vis: vis, anchorTop: 300, count: 3)
        check(left.slot(at: CGPoint(x: 4, y: left.top + 30)) == 1 && left.cardOrigin(0, size: card, feather: 14).x + 14 >= StackLayout.outWidth + 4,
              "on the left edge: same bands, cards come out to the right of it")
        return all
    }

    /// Live sources (Glass/CardSources.swift) against a real little HTTP server on this Mac: polling, `path`,
    /// svc:// names, server-sent events, errors, refusing other hosts, and stopping when the card goes.
    static func liveSources() -> Bool {
        var all = true
        func check(_ c: Bool, _ what: String) { print(c ? "  ✓ \(what)" : "  ✗ \(what)"); all = all && c }
        let server = """
        import http.server, json, sys, time, threading
        n = {"v": 0}
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path == "/stats":
                    n["v"] += 1
                    b = json.dumps({"data": {"online": 12, "hits": n["v"]}}).encode()
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b)
                elif self.path == "/flaky":
                    n["f"] = n.get("f", 0) + 1
                    if n["f"] == 1:
                        self.send_response(503); self.end_headers(); self.wfile.write(b"starting"); return
                    b = json.dumps({"ok": n["f"]}).encode()
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b)
                elif self.path == "/zh":
                    self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
                    ev = ('data: {"t": "评测进度 第%d题"}\\n\\n' % 1).encode()
                    cut = ev.index("进".encode()) + 1   # in the middle of a character
                    self.wfile.write(ev[:cut]); self.wfile.flush(); time.sleep(0.25)
                    self.wfile.write(ev[cut:]); self.wfile.flush(); time.sleep(30)
                elif self.path == "/bad":
                    self.send_response(500); self.end_headers(); self.wfile.write(b"boom")
                elif self.path == "/events":
                    self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
                    for i in range(3):
                        self.wfile.write(("event: tick\\ndata: {\\"i\\": %d}\\n\\n" % i).encode()); self.wfile.flush(); time.sleep(0.3)
                    time.sleep(30)
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        print(s.server_address[1], flush=True)
        s.serve_forever()
        """
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-c", server]
        let out = Pipe()
        proc.standardOutput = out
        do { try proc.run() } catch { print("  ✗ could not start the test server: \(error)"); return false }
        defer { proc.terminate() }
        let portLine = String(decoding: out.fileHandleForReading.availableData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        guard let port = Int(portLine) else { print("  ✗ the test server gave no port (\(portLine))"); return false }
        let base = "http://127.0.0.1:\(port)"

        let cs = CardSources.shared
        var got: [String: [[String: Any]]] = [:]
        cs.deliver = { card, d in got[card, default: []].append(d) }
        cs.services = ["demo": base]
        func spin(_ secs: Double) { RunLoop.main.run(until: Date().addingTimeInterval(secs)) }

        cs.set("c1", ["s": ["url": base + "/stats", "every": 1, "path": "data"]])
        spin(2.6)
        let vals = (got["c1"] ?? []).compactMap { ($0["value"] as? [String: Any])?["hits"] as? Int }
        check(vals.count >= 2 && vals == vals.sorted() && Set(vals).count == vals.count, "polls every second, the app itself (\(vals))")
        check(((got["c1"] ?? []).first?["value"] as? [String: Any])?["online"] as? Int == 12, "path: only data.* reaches the card")
        cs.remove("c1")
        let n = got["c1"]?.count ?? 0
        spin(1.5)
        check((got["c1"]?.count ?? 0) == n, "the card goes: polling stops")

        cs.set("c2", ["s": ["url": "svc://demo/stats", "every": 5, "path": "data.online"], "x": ["url": "svc://nope/stats"]])
        spin(0.8)
        check((got["c2"] ?? []).contains { $0["name"] as? String == "s" && $0["value"] as? Int == 12 }, "svc://demo/… goes to the service's address")
        check((got["c2"] ?? []).contains { ($0["error"] as? String ?? "").contains("服务「nope」还没有") }, "an unknown service is an error the card can show")
        cs.remove("c2")

        cs.set("c5", ["f": ["url": base + "/flaky", "every": 20]])
        spin(1.6)
        check((got["c5"] ?? []).contains { $0["error"] != nil } && (got["c5"] ?? []).contains { ($0["value"] as? [String: Any])?["ok"] as? Int == 2 },
              "a failing source is tried again within a second or two, not a whole period later")
        cs.remove("c5")

        cs.set("c6", ["s": ["url": "svc://late/stats", "every": 20, "path": "data.online"]])
        spin(0.3)
        cs.services["late"] = base
        cs.servicesChanged()
        spin(0.3)
        check((got["c6"] ?? []).contains { $0["value"] as? Int == 12 }, "a service that appears: its sources fetch again at once")
        cs.remove("c6")
        cs.services.removeValue(forKey: "late")

        cs.set("c7", ["z": ["url": base + "/zh", "stream": true, "path": "t"]])
        spin(0.9)
        let zh = (got["c7"] ?? []).compactMap { $0["value"] as? String }
        check(zh == ["评测进度 第1题"], "an event split in the middle of a Chinese character arrives whole (\(zh))")
        cs.remove("c7")

        cs.set("c3", ["e": ["url": base + "/events", "stream": true, "path": "i"]])
        spin(1.6)
        let ticks = (got["c3"] ?? []).compactMap { $0["value"] as? Int }
        check(ticks == [0, 1, 2], "server-sent events arrive one by one, as they are sent (\(ticks))")
        cs.remove("c3")

        cs.set("c4", ["b": ["url": base + "/bad"], "o": ["url": "https://example.com/x"]])
        spin(0.8)
        let errs = (got["c4"] ?? []).compactMap { $0["error"] as? String }
        check(errs.contains { $0.contains("HTTP 500") }, "an HTTP error reaches the card as an error")
        check(errs.contains { $0.contains("只能是这台 Mac 上的地址") }, "an address that isn't this Mac is refused")
        cs.remove("c4")
        return all
    }

    /// Saved cards (Glass/SavedCards.swift) in a temp folder: keep, update in place, rename, put back, delete, 0600.
    static func savedCards() -> Bool {
        var all = true
        func check(_ c: Bool, _ what: String) { print(c ? "  ✓ \(what)" : "  ✗ \(what)"); all = all && c }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("genie-saved-\(UUID().uuidString.prefix(6))")
        let store = SavedCards(dir: dir)
        let spec: [String: Any] = ["kind": "panel", "title": "本周待办", "blocks": [["type": "text", "md": "发 0.3.21"]]]
        var first: String?
        store.save(from: "c_1", spec: spec, text: "本周待办\n发 0.3.21", size: CGSize(width: 420, height: 380), pinned: true, panel: nil) { first = $0 }
        check(first != nil && store.isSaved("c_1"), "a card is kept, and the card on screen knows it is saved")
        var spec2 = spec; spec2["blocks"] = [["type": "text", "md": "发 0.3.22"]]
        var second: String?
        store.save(from: "c_1", spec: spec2, text: "本周待办\n发 0.3.22", size: nil, pinned: false, panel: nil) { second = $0 }
        check(second == first && store.entries.count == 1, "saving the same card again updates its entry")
        check(((store.entry(first!)?["spec"] as? [String: Any])?["blocks"] as? [[String: Any]])?.first?["md"] as? String == "发 0.3.22", "…with what it holds now")
        store.rename(first!, "下周待办")
        check(store.entry(first!)?.str("title") == "下周待办" && (store.entry(first!)?["spec"] as? [String: Any])?.str("title") == "下周待办", "renaming changes the title it comes back with")
        let r = store.restorable(first!)
        check(r != nil && r!.size == nil && r!.pinned == false, "putting it back gives its spec, its size (none: auto) and pinned")
        check(store.isSaved("saved.\(first!)"), "the card put back (saved.<id>) counts as that saved card")
        store.forget("c_1")
        check(!store.isSaved("c_1"), "a closed card's id (c_1 starts over next run) no longer points at the entry")
        let attrs = try? FileManager.default.attributesOfItem(atPath: dir.appendingPathComponent("cards.json").path)
        check((attrs?[.posixPermissions] as? NSNumber)?.intValue == 0o600, "cards.json is 0600")
        let again = SavedCards(dir: dir)
        check(again.entries.count == 1 && again.entry(first!)?.str("title") == "下周待办", "it is all still there after a restart")
        let listed = again.list(onScreen: ["saved.\(first!)"])
        check(listed.first?["onScreen"] as? Bool == true && listed.first?["spec"] == nil, "the list for settings says it is on screen, and leaves the spec out")
        again.remove(first!)
        check(again.entries.isEmpty && SavedCards(dir: dir).entries.isEmpty, "deleting removes it for good")
        try? FileManager.default.removeItem(at: dir)
        return all
    }

    static func renderOrb(to dir: URL) {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        Ember.actsAllowed = false   // only the acts a scene asks for
        let home = CGPoint(x: 756, y: 49)          // under the notch
        let open = CGPoint(x: 756, y: 320)         // somewhere in the middle of the screen (dragged there)
        typealias Setup = (Ember, Aura) -> Void
        typealias Scene = (name: String, secs: Double, at: CGPoint, setup: Setup)
        let c = home
        let states: [Scene] = [
            ("1-idle", 1.4, c, { _, _ in }),
            ("2-connecting-a", 1.3, c, { e, _ in e.senses = .init(hearing: false, seeing: false, connecting: true) }),
            ("3-connecting-b", 1.6, c, { e, _ in e.senses = .init(hearing: false, seeing: false, connecting: true) }),
            ("4-thinking", 1.2, c, { e, a in a.mode = .thinking; e.mode = .thinking }),
            ("5-cant-see", 1.6, c, { e, _ in e.senses = .init(hearing: true, seeing: false, connecting: false) }),
            ("6-cant-hear", 1.4, c, { e, _ in e.senses = .init(hearing: false, seeing: true, connecting: false) }),
            ("7-voice-off", 1.6, c, { e, _ in e.senses = .init(hearing: false, seeing: false, connecting: false) }),
            ("8-looking-a", 0.5, c, { e, _ in e.peek(for: 3) }),
            ("9-looking-b", 1.5, c, { e, _ in e.peek(for: 3) }),
            ("10-fan-all-on", 1.2, c, { e, _ in e.hovered = true; SenseFan.preview(into: e.dustField, around: c, on: [true, true, true, true]) }),
            ("11-fan-mixed", 1.2, c, { e, _ in
                e.hovered = true
                e.senses = .init(hearing: false, seeing: true, connecting: false)
                SenseFan.preview(into: e.dustField, around: c, on: [false, true, true, false], hovered: 2)
            }),
            ("12-asleep", 400, c, { _, _ in }),
        ]
        renderSheet(states, name: "orb-sheet", dir: dir)

        // idle acts: under the notch (their "sky" is below the orb there) and somewhere open
        var acts: [Scene] = Ember.Act.allCases.map { a in (a.rawValue, 2.4, home, { e, _ in e.perform(a, seconds: 30) }) }
        for a in [Ember.Act.music, .juggle, .stars, .sing, .bubble] {
            acts.append((a.rawValue + "-open", 2.4, open, { e, _ in e.perform(a, seconds: 30) }))
        }
        renderSheet(acts, name: "acts-sheet", dir: dir)

        // colour themes: the same orb in each palette, idle and while it listens to music
        let keep = Prefs.theme
        var themed: [Scene] = []
        for p in Theme.all {
            themed.append((p.name, 2.4, home, { e, _ in Theme.use(p); e.perform(.music, seconds: 30) }))
        }
        renderSheet(themed, name: "themes-sheet", dir: dir, themed: true)
        Theme.use(Theme.all.first { $0.id == keep } ?? Theme.all[0])
    }

    private static func renderSheet(_ scenes: [(name: String, secs: Double, at: CGPoint, setup: (Ember, Aura) -> Void)],
                                    name sheetName: String, dir: URL, themed: Bool = false) {
        let display = DisplayInfo(frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
                                  notch: SIMD4(656, 856, 32, 9), cornerRadius: 10, scale: 2)
        var shots: [(String, CGImage)] = []
        var cropSize = CGSize(width: 240, height: 200)
        for (name, secs, c, setup) in scenes {
            // under the notch the act's sky is below the orb; in the open it is above
            let crop = c.y < 120 ? CGRect(x: (c.x - 60) * 2, y: (c.y - 34) * 2, width: 240, height: 200)
                                 : CGRect(x: (c.x - 60) * 2, y: (c.y - 50) * 2, width: 240, height: 200)
            cropSize = crop.size
            if themed { setup(Ember(dust: DustField(capacity: 4)), Aura()) }   // set the palette before anything is made
            let aura = Aura(), dust = DustField(capacity: 600), ember = Ember(dust: dust)
            ember.show(at: c)
            aura.mode = .ambient
            setup(ember, aura)
            let base = CACurrentMediaTime()
            var t: Double = 0
            let dt: CGFloat = 1.0 / 120
            while t < secs {
                t += Double(dt)
                aura.step(dt: dt)
                ember.update(now: base + t, dt: dt)
                dust.step(dt: dt, now: base + t)
            }
            guard let img = OffscreenRender.render(display: display, aura: aura, dust: dust, time: t, background: (0.13, 0.14, 0.17)),
                  let cut = img.cropping(to: crop) else { Log.error("orb render failed: \(name)"); continue }
            shots.append((name, cut))
            try? NSBitmapImageRep(cgImage: cut).representation(using: .png, properties: [:])?
                .write(to: dir.appendingPathComponent("\(sheetName)-\(name).png"))
        }
        // contact sheet, 3 per row, scaled 2× with labels
        let cols = 3, w = cropSize.width * 2, h = cropSize.height * 2 + 36
        let sheet = NSImage(size: NSSize(width: w * CGFloat(cols), height: h * CGFloat((shots.count + cols - 1) / cols)), flipped: true) { r in
            NSColor(srgbRed: 0.13, green: 0.14, blue: 0.17, alpha: 1).setFill(); r.fill()
            for (i, s) in shots.enumerated() {
                let x = CGFloat(i % cols) * w, y = CGFloat(i / cols) * h
                NSGraphicsContext.current?.imageInterpolation = .none
                NSImage(cgImage: s.1, size: NSSize(width: cropSize.width, height: cropSize.height)).draw(in: NSRect(x: x, y: y, width: w, height: h - 36))
                (s.0 as NSString).draw(at: NSPoint(x: x + 14, y: y + h - 30), withAttributes: [.font: NSFont.systemFont(ofSize: 18, weight: .medium),
                                                                                       .foregroundColor: NSColor.white.withAlphaComponent(0.7)])
            }
            return true
        }
        if let tiff = sheet.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) {
            try? rep.representation(using: .png, properties: [:])?.write(to: dir.appendingPathComponent("\(sheetName).png"))
            Log.info("wrote \(dir.appendingPathComponent("\(sheetName).png").path)")
        }
    }

    /// Renders sample cards and the mist through the real web UI and snapshots them (layout check, no blur).
    final class WebSnap: NSObject, WKNavigationDelegate {
        let window: NSWindow
        let web: WKWebView
        let script: String
        let out: URL
        let done: () -> Void
        let fit: Bool
        /// `fit`: size the window to the page's #root like the real glass panels do (exposes clipping at the edges).
        init(script: String, size: CGSize, out: URL, dark: Bool, fit: Bool = false, done: @escaping () -> Void) {
            self.script = script; self.out = out; self.done = done; self.fit = fit
            window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: size.width, height: size.height),
                              styleMask: .borderless, backing: .buffered, defer: false)
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            window.backgroundColor = dark ? NSColor(calibratedWhite: 0.16, alpha: 1) : NSColor(calibratedWhite: 0.92, alpha: 1)
            web = WKWebView(frame: NSRect(origin: .zero, size: size))
            web.setValue(false, forKey: "drawsBackground")
            super.init()
            web.navigationDelegate = self
            window.contentView = web
            window.alphaValue = 0.02
            window.orderFrontRegardless()
            let dir = Resources.webDir
            // settings-*.png render the settings page (with its browser mock backend); everything else is glass.html
            let page = out.lastPathComponent.hasPrefix("settings") ? "settings.html" : "glass.html"
            web.loadFileURL(dir.appendingPathComponent(page), allowingReadAccessTo: dir)
        }
        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            let bg = window.appearance?.name == .darkAqua ? "#26272d" : "#e8e8ee"
            let prefix = out.lastPathComponent.hasPrefix("settings") ? "" : "document.body.style.background='\(bg)';"
            web.evaluateJavaScript(prefix + script) { _, e in if let e { Log.error("snap js: \(e)") } }
            if fit {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
                    self.web.evaluateJavaScript("[document.getElementById('root').offsetWidth, document.getElementById('root').offsetHeight]") { v, _ in
                        guard let a = v as? [NSNumber], a.count == 2 else { return }
                        let size = CGSize(width: CGFloat(a[0].doubleValue), height: CGFloat(a[1].doubleValue))
                        self.window.setContentSize(size)
                        self.web.frame = NSRect(origin: .zero, size: size)
                        Log.info("snap fit \(self.out.lastPathComponent): \(size)")
                    }
                }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.2) {
                self.web.takeSnapshot(with: nil) { img, err in
                    if let img, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) {
                        try? rep.representation(using: .png, properties: [:])?.write(to: self.out)
                        Log.info("wrote \(self.out.path)")
                    } else { Log.error("snapshot failed: \(String(describing: err))") }
                    self.done()
                }
            }
        }
    }

    static let sampleCard: [String: Any] = [
        "kind": "panel", "title": "季度销售", "sigil": "chart",
        "blocks": [
            ["type": "metric", "label": "三月", "value": "128", "unit": "万", "delta": "+21%", "trend": "up"],
            ["type": "chart", "mark": "bar", "x": "month", "y": "sales",
             "data": [["month": "1月", "sales": 96], ["month": "2月", "sales": 106], ["month": "3月", "sales": 128]]],
            ["type": "list", "items": ["三月环比增长 21%", "华东贡献最大，占 38%", "退货率降到 2.1%"]],
            ["type": "actions", "items": [["label": "插入到文档", "say": "把这个图插入到文档"], ["label": "复制", "copy": "128 万"]]],
        ],
        "source": [["label": "Q3.numbers"]],
    ]

    static func snapAll(to dir: URL, completion: @escaping () -> Void) {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let cardJSON = String(data: try! JSONSerialization.data(withJSONObject: sampleCard), encoding: .utf8)!
        let confirm: [String: Any] = ["kind": "panel", "title": "发送前确认", "sigil": "mail", "tone": "warn",
            "blocks": [["type": "confirm", "summary": "把回复发给 张三", "details": "主题：Re: 周四会议\n正文：周四下午没问题，到时见。", "danger": false],
                       ["type": "actions", "items": [["label": "发送", "confirm": true], ["label": "取消", "confirm": false]]]]]
        let confirmJSON = String(data: try! JSONSerialization.data(withJSONObject: confirm), encoding: .utf8)!
        let task: [String: Any] = ["kind": "glimpse", "title": "整理桌面截图", "sigil": "spark",
            "blocks": [["type": "steps", "items": [["label": "找到 23 张截图", "state": "done"], ["label": "按日期分组", "state": "active"], ["label": "移动到「截图」文件夹", "state": "todo"]]]]]
        let taskJSON = String(data: try! JSONSerialization.data(withJSONObject: task), encoding: .utf8)!
        // What connectors (Claude Code) actually send: markdown with headings, lists, a table and code; a live card whose
        // table rows arrive as objects, with a canvas list that grows (it must not be cut off)
        let cxMarkdown: [String: Any] = ["kind": "panel", "title": "评测结论", "sigil": "doc", "blocks": [["type": "text", "md":
            "**retail 8/114** · 进行中\n\n## 结论\n- 成功 **7**\n- 失败 **1**\n  - 任务 `#5`：过早转人工\n- [x] telecom 定稿\n- [ ] airline 二轮\n\n| 跑批 | 进度 | 通过率 |\n|---|---:|---:|\n| Airline | 50/50 | 82.0% |\n| Telecom | 106/114 | 93.0% |\n\n```\npython run.py --domain retail\n```\n详见 https://example.com/report"]]]
        let cxLive: [String: Any] = ["kind": "panel", "title": "{{p.标题}}", "sigil": "chart", "dock": "stay", "sources": ["p": ["url": "svc://x/p"]],
            "blocks": [["type": "progress", "label": "完成", "value": "{{p.pct}}"],
                       ["type": "table", "columns": ["任务", "状态", "用时"], "rows": "{{p.rows}}"],
                       ["type": "canvas", "html": "<div id=b style='font:12px/1.7 -apple-system;color:var(--fg2)'></div><script>b.innerHTML=Array.from({length:9},(_, i)=>'<div>w0'+i+' · 任务 '+(i*7+3)+' · 已跑 '+(i*4)+' 分钟</div>').join('')</script>"],
                       ["type": "chart", "mark": "area", "data": [["22:10", "60%"], ["22:24", "71%"], ["22:34", "75%"], ["23:00", "78.3%"]]]]]
        let cxData = "GenieUI.data({name:'p',value:{标题:'Retail 评测进度',pct:0.42,rows:[{name:'#5',state:'失败',t:'12 分'},{name:'#30',state:'通过',t:'9 分'}]}})"
        let cxMarkdownJSON = String(data: try! JSONSerialization.data(withJSONObject: cxMarkdown), encoding: .utf8)!
        let cxLiveJSON = String(data: try! JSONSerialization.data(withJSONObject: cxLive), encoding: .utf8)!
        let jobs: [(String, String, CGSize, Bool)] = [
            ("cx-markdown-dark.png", "GenieUI.init('card',14);GenieUI.render(\(cxMarkdownJSON));GenieUI.reveal()", CGSize(width: 420, height: 560), true),
            ("cx-live-dark.png", "GenieUI.init('card',14);GenieUI.render(\(cxLiveJSON));GenieUI.reveal();\(cxData)", CGSize(width: 420, height: 720), true),
            ("card-dark.png", "GenieUI.init('card',14);GenieUI.render(\(cardJSON));GenieUI.reveal()", CGSize(width: 420, height: 520), true),
            ("card-light.png", "GenieUI.init('card',14);GenieUI.render(\(cardJSON));GenieUI.reveal()", CGSize(width: 420, height: 520), false),
            ("confirm-light.png", "GenieUI.init('card',14);GenieUI.render(\(confirmJSON));GenieUI.reveal()", CGSize(width: 420, height: 320), false),
            ("task-dark.png", "GenieUI.init('card',14);GenieUI.render(\(taskJSON));GenieUI.reveal()", CGSize(width: 320, height: 240), true),
            ("mist-dark.png", "document.head.insertAdjacentHTML('beforeend','<style>*{transition:none!important}</style>');GenieUI.init('mist',84,'dark');GenieUI.mist.say({text:'好，我把三份报告的要点整理好了，放在右边。华东区贡献最大，退货率也降到了百分之二点一。',paced:false});GenieUI.mist.reveal(999)", CGSize(width: 760, height: 330), true),
            ("mist-busy.png", "document.body.style.backgroundImage='repeating-linear-gradient(0deg, transparent 0 13px, #9a9aa2 13px 16px), repeating-linear-gradient(90deg, transparent 0 7px, #26272d 7px 9px)';document.head.insertAdjacentHTML('beforeend','<style>*{transition:none!important}</style>');GenieUI.init('mist',84,'dark');GenieUI.mist.say({text:'好，我把三份报告的要点整理好了，放在右边。华东区贡献最大，退货率也降到了百分之二点一。',paced:false});GenieUI.mist.reveal(999)", CGSize(width: 760, height: 330), true),
            ("mist-light.png", "document.head.insertAdjacentHTML('beforeend','<style>*{transition:none!important}</style>');GenieUI.init('mist',84,'light');GenieUI.mist.say({text:'好，我把三份报告的要点整理好了，放在右边。华东区贡献最大，退货率也降到了百分之二点一。',paced:false});GenieUI.mist.reveal(999)", CGSize(width: 760, height: 330), false),
            ("settings-home.png", "0", CGSize(width: 1000, height: 700), true),
            ("settings-small.png", "0", CGSize(width: 880, height: 600), true),
            ("settings-sheet.png", "setTimeout(()=>Settings.go('persona'),1100)", CGSize(width: 1000, height: 700), true),
            ("input-light.png", "GenieUI.init('mist',30);GenieUI.mist.input({referents:[{label:'Safari · Apple 官网',kind:'window'}],placeholder:'要我做什么？'})", CGSize(width: 560, height: 160), false),
        ]
        // The mist input exactly as the panel shows it: window sized to the page, feather as in Mist.
        let still = "document.head.insertAdjacentHTML('beforeend','<style>*{transition:none!important;animation-play-state:paused!important}</style>');"
        let busy = "document.body.style.backgroundImage='repeating-linear-gradient(0deg, transparent 0 13px, #9a9aa2 13px 16px), repeating-linear-gradient(90deg, transparent 0 7px, #26272d 7px 9px)';"
        let input = "GenieUI.mist.input({referents:[{label:'Safari · Apple 官网',kind:'window'}],placeholder:'要我做什么？'});setTimeout(()=>{const i=document.querySelector('.inp');i.textContent='把这页的要点整理成三条';i.dispatchEvent(new Event('input'))},200)"
        let f = Mist.feather
        let fitJobs: [(String, String, Bool)] = [
            ("input-dark-on-white.png", "document.body.style.background='#ffffff';" + still + "GenieUI.init('mist',\(f),'dark');" + input, false),
            ("input-dark-on-busy.png", busy + still + "GenieUI.init('mist',\(f),'dark');" + input, true),
            ("input-light-on-dark.png", "document.body.style.background='#1b1c22';" + still + "GenieUI.init('mist',\(f),'light');" + input, true),
            ("input-light-on-busy.png", busy + still + "GenieUI.init('mist',\(f),'light');" + input, false),
            ("mist-dark-on-white.png", "document.body.style.background='#ffffff';" + still + "GenieUI.init('mist',\(f),'dark');GenieUI.mist.say({text:'好，我把三份报告的要点整理好了，放在右边。',paced:false});GenieUI.mist.reveal(999)", false),
        ]
        let only = ProcessInfo.processInfo.environment["OPENGENIE_SNAP_ONLY"]
        let all: [(String, String, CGSize, Bool, Bool)] = (jobs.map { ($0.0, $0.1, $0.2, $0.3, false) }
            + fitJobs.map { ($0.0, $0.1, CGSize(width: 900, height: 600), $0.2, true) })
            .filter { only == nil || $0.0.hasPrefix(only!) }
        var holders: [WebSnap] = []
        func next(_ i: Int) {
            guard i < all.count else { completion(); return }
            let j = all[i]
            let s = WebSnap(script: j.1, size: j.2, out: dir.appendingPathComponent(j.0), dark: j.3, fit: j.4) { next(i + 1) }
            holders.append(s)
        }
        next(0)
        _ = holders
    }
}
