import AppKit
import AVFoundation
import WebKit

/// Glass cards: creation, streaming updates, placement (orbit + shelf) and the sand→glass transitions (02 §7).
final class Cards {
    static let shared = Cards()
    private let sessionURL: URL

    init(sessionURL: URL = Resources.supportDir.appendingPathComponent("cards-session.json")) {
        self.sessionURL = sessionURL
    }

    private(set) var panels: [String: GlassPanel] = [:]
    private var anchors: [String: CGRect] = [:]
    private var placed: Set<String> = []
    var styles: [String: CardStyle] = [:]
    private(set) var titles: [String: String] = [:]
    /// What was under the pointer at the last right-click on each card (the page sends it just before the menu opens).
    struct MenuContext { var selection: String; var link: String?; var at: CFTimeInterval; var fold: [String: Any]? = nil }
    var menuContext: [String: MenuContext] = [:]
    private var counter = 0
    var onAction: ((String, [String: Any], [String: Any]?) -> Void)?
    var onClosed: ((String) -> Void)?

    // MARK: Docking (docs/02 §7)
    /// A card that shows for a while and then tucks into the screen edge, popping out while hovered.
    struct Dock {
        var home: CGPoint                 // top-left when out (CG)
        var sliver: CGRect                // the strip still on screen while tucked (CG, hover target)
        var tucked: Bool
        var notBefore: CFTimeInterval     // show at least until this moment
        var outsideSince: CFTimeInterval?
        var readyAt: CFTimeInterval       // the tuck animation is done; hovering from now on pops it
        var gen: Int                      // bumps on every tuck/pop so stale animations can't win
        var byHover = false               // out because the pointer is on its tab: folds soon after the pointer leaves
    }
    var docks: [String: Dock] = [:]
    private var dockWatch: Timer?
    private var discardTimers: [String: Timer] = [:]
    /// Tucked cards, per display edge, layered like files (EdgeStack); card id → its stack's key.
    private var stacks: [String: EdgeStack] = [:]
    private var stackOf: [String: String] = [:]
    private var moveMonitors: [Any] = []
    /// Cards the user pinned (header pin / menu): they stay pinned when their content is updated.
    private var pins: Set<String> = []
    /// Collections (below): collection card id → its entries; a card in one → that collection; and where a card came
    /// from when that matters ("notices": an entry taken out of the notices card can go back in).
    var collections: [String: CardCollection] = [:]
    var memberOf: [String: String] = [:]
    var origins: [String: String] = [:]
    var collectionSeq = 0
    /// Session (docs/02 §7.10): what each card holds now (the page reports it), its hand-made size, the order cards
    /// came up in, and where cards coming back after a restart should go.
    var liveSpecs: [String: [String: Any]] = [:]
    /// What each card's page reported about itself: script errors, local requests, live sources (docs/02 §7.11).
    var health: [String: [String: Any]] = [:]
    private var renderIDs: [String: String] = [:]
    /// The spec each card was last shown with (which card services it uses, docs/02 §7.13).
    var shownSpecs: [String: [String: Any]] = [:]
    var usedServices: Set<String>? = nil
    var servicesTimer: Timer?
    var userSizes: [String: CGSize] = [:]
    var openOrder: [String] = []
    struct Restore { var origin: CGPoint; var size: CGSize?; var tucked: Bool; var right: Bool?; var byHand: Bool; var slot: Int = 0 }
    var pendingRestore: [String: Restore] = [:]
    var sessionTimer: Timer?
    /// armDock for the collections code.
    func armDockPublic(_ id: String) { armDock(id) }

    static let feather: CGFloat = 14

    var ids: [String] { Array(panels.keys) }

    func frame(of id: String) -> CGRect? {
        guard let p = panels[id], p.isVisible else { return nil }
        return p.cgFrame.insetBy(dx: Cards.feather, dy: Cards.feather)
    }

    @discardableResult
    func show(id: String?, spec: [String: Any], anchor: CGRect?, wake: Bool = true) -> String {
        let cid = id ?? { counter += 1; return "c_\(counter)" }()
        if let col = memberOf[cid], let cp = panels[col] {   // it lives in a collection now: its entry is updated
            var keep = spec; keep.removeValue(forKey: "blocks")
            collections[col]?.members[cid] = keep
            cp.call("GenieUI.collect", ["update": ["id": cid, "title": spec.str("title") ?? "", "blocks": spec["blocks"] ?? []]])
            if wake { armDock(col) }
            return cid
        }
        // A delayed receipt from an older version must not verify a redraw.
        health.removeValue(forKey: cid)
        let renderID = UUID().uuidString
        renderIDs[cid] = renderID
        let render: [String: Any] = ["spec": spec, "renderID": renderID]
        if let a = anchor { anchors[cid] = a }
        var style = CardStyle(spec)
        if pins.contains(cid) { style.dock = "stay" }   // a new version of a card the user pinned stays pinned
        styles[cid] = style
        titles[cid] = spec.str("title") ?? ""
        if let p = panels[cid] {
            p.call("GenieUI.renderVersion", render)
            p.call("GenieUI.state", uiState(cid))
            shownSpecs[cid] = spec
            CardSources.shared.set(cid, spec["sources"])
            reportServices()
            if wake { armDock(cid) }   // a card that was tucked pops out to show what changed, then rests again
            return cid
        }
        let st = styles[cid]!
        // Just under the mist (popUpMenu): statusBar-level panels are hidden above full-screen apps.
        let p = GlassPanel(page: "glass.html", feather: st.fullscreen ? 0 : Cards.feather, radius: CGFloat(st.radius ?? 22),
                           material: .popover, level: NSWindow.Level(rawValue: NSWindow.Level.popUpMenu.rawValue - 1))
        p.backdrop = st.glass ? .glass : .none
        p.alphaValue = 0
        p.ignoresMouseEvents = true
        p.takesFocusOnClick = st.interactive && st.focusable   // forms, todo lists, canvases: clicks give it the keyboard
        p.onResignKey = { [weak p] in p?.js("GenieUI.blurred && GenieUI.blurred()") }
        p.contextMenu = { [weak self, weak p] menu, hasSelection in
            guard let self, let p else { return }
            self.fillMenu(menu, cid, p, hasSelection: hasSelection)
        }
        if st.fullscreen {
            let screen = anchor.flatMap { Geo.screen(for: $0) } ?? NSScreen.screens[0]
            p.fixedSize = true
            p.place(topLeft: Geo.toCG(screen.frame).origin, size: screen.frame.size)
        } else {
            p.setFrame(NSRect(x: -10, y: -10, width: 8, height: 8), display: false)
            p.keepOnScreen = { [weak self] origin, size, manual in
                guard let self, self.placed.contains(cid) else { return origin }
                if self.docks[cid]?.tucked == true { return nil }
                if !manual, let slot = self.slotHome(cid, size: size) { return slot }
                return Cards.clamp(origin, size: size, near: CGRect(origin: origin, size: size))
            }
        }
        p.orderFrontRegardless()   // keep the page "visible" so WebKit lays it out and runs timers
        p.js("GenieUI.init('card', \(st.fullscreen ? 0 : Int(Cards.feather)))")
        tellRoom(p, screen: anchor.flatMap { Geo.screen(for: $0) } ?? NSScreen.screens[0])
        p.call("GenieUI.services", CardSources.shared.services)
        p.call("GenieUI.renderVersion", render)
        shownSpecs[cid] = spec
        CardSources.shared.set(cid, spec["sources"])
        p.call("GenieUI.state", uiState(cid))
        if let r = pendingRestore[cid], let us = r.size { p.call("GenieUI.setSize", ["w": us.width, "h": us.height]) }
        openOrder.removeAll { $0 == cid }
        openOrder.append(cid)
        sessionDirty()
        reportServices()
        if st.fullscreen { DispatchQueue.main.async { self.firstPlacement(cid, p) } }
        if let ttl = st.ttl { DispatchQueue.main.asyncAfter(deadline: .now() + ttl) { [weak self] in self?.close(cid) } }
        p.onMessage = { [weak self, weak p] m in
            guard let self, let p else { return }
            switch m.str("type") {
            case "size":
                guard self.panels[cid] === p, !(self.styles[cid]?.fullscreen ?? false) else { break }
                if self.placed.contains(cid) { self.rememberHome(cid, p) } else { self.firstPlacement(cid, p) }
            case "action": if let a = m.dict("action") {
                Stage.shared.userActivity()
                // a button on a card inside a collection: it is that card's button, for that card's owner
                if let member = m.str("member") { self.onAction?(member, a, m.dict("memberSpec")) }
                else { self.onAction?(cid, a, m.dict("spec")) }
            }
            case "spec":   // what the card holds now (after a render / patch / resize): kept for after a restart
                if let sp = m.dict("spec") { self.liveSpecs[cid] = sp }
                if let us = m.dict("userSize"), let w = us.num("w"), let h = us.num("h"), w > 0 || h > 0 {
                    self.userSizes[cid] = CGSize(width: w, height: h)
                } else { self.userSizes.removeValue(forKey: cid) }
                self.sessionDirty()
            case "cardTitle":
                if self.panels[cid] === p, let version = self.renderIDs[cid], version == m.str("renderID") {
                    self.titles[cid] = m.str("title") ?? ""
                }
            case "health":
                if self.panels[cid] === p, let version = self.renderIDs[cid], version == m.str("renderID"),
                   let hl = m.dict("health") { self.health[cid] = hl }
            case "detach": if let member = m.dict("member") { self.detach(from: cid, member) }
            case "memberClosed": if let id = m.str("id") { self.memberClosed(in: cid, id) }
            case "actions": Mist.shared.choices(id: cid, items: (m["items"] as? [[String: Any]]) ?? [], prompt: nil)
            case "fetch": self.cardFetch(cid, m, p)
            case "drag":
                let dx = m.num("dx") ?? 0, dy = m.num("dy") ?? 0
                let want = CGPoint(x: p.topLeft.x + dx, y: p.topLeft.y + dy)
                let size = p.targetSize
                p.place(topLeft: Cards.clamp(want, size: size, near: CGRect(origin: want, size: size)), size: size)
                self.anchors[cid] = nil
                if let s = Geo.screen(containing: p.cgFrame.center) { self.tellRoom(p, screen: s) }   // another display, other room
                // the user placed it by hand: it stays where they put it
                self.undock(cid)
                self.sessionDirty()
            case "close": self.close(cid, mode: "dissolve"); self.onClosed?(cid)
            case "dragEnd", "flick":   // let go at a screen edge, or thrown toward one: it tucks in there
                self.dropped(cid, vx: m.num("vx") ?? 0, vy: m.num("vy") ?? 0)
            case "pin": self.setPinned(cid, m.bool("on") ?? !(self.styles[cid]?.dock == "stay"))
            case "save": self.save(cid, m, p)
            case "hover": NotificationCenter.default.post(name: .genieCardHover, object: cid)
            case "focus":   // the page wants the keyboard (a field got focus, a canvas asked for it)
                if p.takesFocusOnClick, !p.isKeyWindow { p.focusForTyping() }
                if p.isKeyWindow { p.js("GenieUI.focused()") }
                if var d = self.docks[cid] { d.outsideSince = nil; d.notBefore = max(d.notBefore, CACurrentMediaTime() + 1.5); self.docks[cid] = d }
            case "menuctx":   // right-click: what was under the pointer, just before WebKit's menu opens (CardMenu)
                self.menuContext[cid] = MenuContext(selection: m.str("selection") ?? "", link: m.str("link"), at: CACurrentMediaTime(), fold: m.dict("fold"))
            case "unfocus":   // Esc in a card: give the keyboard back to whatever had it
                if p.isKeyWindow { p.makeFirstResponder(nil); p.resignKey() }
            default: break
            }
        }
        panels[cid] = p
        return cid
    }

    /// What the card's header shows: pinned, saved.
    private func uiState(_ id: String) -> [String: Any] {
        ["pinned": styles[id]?.dock == "stay", "saved": SavedCards.shared.isSaved(id)]
    }

    /// Pin a card so it stays out (dock "stay"), or let it tuck away again (dock "tuck").
    func setPinned(_ id: String, _ on: Bool) {
        guard var st = styles[id] else { return }
        st.dock = on ? "stay" : "tuck"
        styles[id] = st
        if on { pins.insert(id) } else { pins.remove(id) }
        sessionDirty()
        panels[id]?.call("GenieUI.state", ["pinned": on])
        if on { if docks[id]?.tucked == true { popOut(id) }; undock(id); discardTimers.removeValue(forKey: id)?.invalidate() }
        armDock(id)
        Stage.shared.ember.play(.nod)
    }

    /// Save the card (header bookmark / 右键 › 保存卡片): the page sent what it holds now; 设置 › 卡片 lists it.
    private func save(_ cid: String, _ m: [String: Any], _ p: GlassPanel) {
        guard let spec = m.dict("spec") else { return }
        let w = m.num("w") ?? 0, h = m.num("h") ?? 0
        let sized = m.bool("sized") ?? false
        SavedCards.shared.save(from: cid, spec: spec, text: m.str("text") ?? "", size: sized ? CGSize(width: w, height: h) : nil,
                               pinned: styles[cid]?.dock == "stay", panel: p) { [weak p] id in
            p?.call("GenieUI.state", ["saved": id != nil, "justSaved": id != nil])
            Stage.shared.ember.play(id != nil ? .nod : .shake)
            Mist.shared.status(id != nil ? "已保存 · 设置 › 卡片 里能找到" : "没存下来")
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) { Mist.shared.status(nil) }
            SettingsWindow.shared.pushApp()
        }
        if var d = docks[cid] { d.outsideSince = nil; d.notBefore = max(d.notBefore, CACurrentMediaTime() + 2); docks[cid] = d }
    }

    /// Put a saved card back on the desktop as it was saved (content, size, pinned). Already on screen: show it.
    @discardableResult
    func restore(saved id: String) -> Bool {
        let cid = "saved.\(id)"
        if let p = panels[cid] {
            if docks[cid]?.tucked == true { popOut(cid) } else { p.orderFrontRegardless() }
            Stage.shared.ember.play(.nod)
            return true
        }
        guard let r = SavedCards.shared.restorable(id) else { return false }
        if r.pinned { pins.insert(cid) }
        show(id: cid, spec: r.spec, anchor: nil)
        if let size = r.size, let p = panels[cid] { p.call("GenieUI.setSize", ["w": size.width, "h": size.height]) }
        Stage.shared.ember.play(.hello)
        return true
    }

    /// The header was let go after a drag. At (or thrown toward) the left or right screen edge, the card tucks into
    /// that edge's stack instead of vanishing; anywhere else it stays where it was put.
    private func dropped(_ cid: String, vx: Double, vy: Double) {
        guard let p = panels[cid], !(styles[cid]?.fullscreen ?? false) else { return }
        let body = p.cgFrame.insetBy(dx: Cards.feather, dy: Cards.feather)
        let m = Geo.mouse()
        guard let screen = Geo.screen(containing: m) ?? Geo.screen(containing: body.center) else { return }
        let sf = Geo.toCG(screen.frame), vis = Geo.visibleFrame(of: screen)
        let atRight = body.maxX >= vis.maxX - 14 || m.x >= sf.maxX - 6
        let atLeft = body.minX <= vis.minX + 14 || m.x <= sf.minX + 6
        let thrown = abs(vx) > 1.6 && abs(vx) > abs(vy) * 1.2   // px per ms, mostly sideways
        if atRight || (thrown && vx > 0) { tuckNow(cid, toRight: true) }
        else if atLeft || (thrown && vx < 0) { tuckNow(cid, toRight: false) }
    }

    /// Tuck a card to the screen edge right away (the menu's 收到屏幕边上, or dropped at an edge: `toRight` = that edge).
    func tuckNow(_ id: String, toRight side: Bool? = nil, rank: Double? = nil) {
        guard let p = panels[id] else { return }
        if docks[id] == nil {   // a stay/pinned card, or one that never docked: right-click still tucks it
            docks[id] = Dock(home: p.topLeft, sliver: .zero, tucked: false,
                             notBefore: 0, outsideSince: nil, readyAt: 0, gen: 0)
            if var st = styles[id] { st.dock = "tuck"; styles[id] = st }   // it folds like any other card from now on
        }
        guard var d = docks[id], !d.tucked else { return }
        d.notBefore = 0
        docks[id] = d
        tuck(id, side: side, rank: rank)
        startDockWatch()
    }

    /// Move a card to the middle of the screen it is on (it stays there: dragged cards no longer tuck).
    func center(_ id: String) {
        guard let p = panels[id] else { return }
        let screen = Geo.screen(containing: p.cgFrame.center) ?? NSScreen.screens[0]
        let v = Geo.visibleFrame(of: screen)
        let size = p.targetSize
        let origin = Cards.clamp(CGPoint(x: v.midX - size.width / 2, y: v.midY - size.height / 2), size: size, near: v)
        anchors[id] = nil
        undock(id)
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = 0.32
            ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.16, 1, 0.3, 1)
            p.animator().setFrame(Geo.toAppKit(CGRect(origin: origin, size: size)), display: true)
        }
        p.topLeft = origin
    }

    /// A hidden page can reflow too. Leave an in-flight tuck alone until its completion takes the latest size.
    private func rememberHome(_ id: String, _ p: GlassPanel) {
        guard var d = docks[id] else { return }
        d.home = d.tucked ? slotHome(id, size: p.targetSize) ?? d.home : p.topLeft
        docks[id] = d
        if d.tucked && !p.isVisible { p.place(topLeft: d.home) }
    }

    /// Top-left (window, CG) for a card of `size` so its visible part (inside the feather) stays on the screen it is
    /// on — the one holding most of it, else the one holding `near`, else the main screen.
    static func clamp(_ origin: CGPoint, size: CGSize, near: CGRect?) -> CGPoint {
        let f = Cards.feather
        let body = CGRect(origin: origin, size: size).insetBy(dx: f, dy: f)
        let screens = NSScreen.screens.map { (s: $0, v: Geo.visibleFrame(of: $0)) }
        let best = screens.max { a, b in a.v.intersection(body).area < b.v.intersection(body).area }
        let pick = (best.map { $0.v.intersection(body).area > 0 } ?? false) ? best
            : near.flatMap { n in screens.first { $0.v.contains(n.center) } } ?? screens.first
        guard let v = pick?.v else { return origin }
        let m: CGFloat = 8
        var x = origin.x, y = origin.y
        if body.width + 2 * m >= v.width { x = v.minX + m - f } else { x = min(max(x, v.minX + m - f), v.maxX - m - size.width + f) }
        if body.height + 2 * m >= v.height { y = v.minY + m - f } else { y = min(max(y, v.minY + m - f), v.maxY - m - size.height + f) }
        return CGPoint(x: x, y: y)
    }

    /// The page caps the card to the room the display has (tall content scrolls inside it): visible area, in points.
    private func tellRoom(_ p: GlassPanel, screen: NSScreen) {
        let v = Geo.visibleFrame(of: screen)
        p.call("GenieUI.room", ["w": Int(v.width - 16), "h": Int(v.height - 16)])
    }

    func patch(_ id: String, ops: [Any]) {
        if let col = memberOf[id], let cp = panels[col] {   // a card in a collection: its entry takes the patch
            cp.call("GenieUI.collect", ["patch": ["id": id, "ops": ops]])
            armDock(col)
            return
        }
        guard let panel = panels[id] else { return }
        for case let op as [String: Any] in ops where op.str("op") == "title" {
            titles[id] = op.str("value") ?? ""
        }
        panel.call("GenieUI.patch", ops)
        armDock(id)   // new content: show it again, then rest (or restart the countdown)
    }

    func contains(_ id: String) -> Bool { panels[id] != nil || memberOf[id] != nil }

    func close(_ id: String, mode: String = "dissolve") {
        defer { origins.removeValue(forKey: id) }   // really closed: where it came from no longer matters
        if let col = memberOf.removeValue(forKey: id) {   // its owner closed a card that lives in a collection
            collections[col]?.members.removeValue(forKey: id)
            collections[col]?.order.removeAll { $0 == id }
            panels[col]?.call("GenieUI.collect", ["remove": id])
            if collections[col]?.order.isEmpty == true { closeCollection(col) }
            return
        }
        if let c = collections.removeValue(forKey: id) {   // closing a collection closes the cards in it
            for m in c.order { memberOf.removeValue(forKey: m); onClosed?(m) }
        }
        closePanel(id, mode: mode)
    }

    /// Take a card's window away (no collection bookkeeping, nobody told): close() and the collection moves use it.
    func closePanel(_ id: String, mode: String = "dissolve") {
        guard let p = panels.removeValue(forKey: id) else { return }
        liveSpecs.removeValue(forKey: id)
        shownSpecs.removeValue(forKey: id)
        CardSources.shared.remove(id)
        reportServices()
        health.removeValue(forKey: id)
        renderIDs.removeValue(forKey: id)
        userSizes.removeValue(forKey: id)
        openOrder.removeAll { $0 == id }
        pendingRestore.removeValue(forKey: id)
        sessionDirty()
        placed.remove(id); anchors[id] = nil
        undock(id)
        pins.remove(id)
        SavedCards.shared.forget(id)
        discardTimers.removeValue(forKey: id)?.invalidate()
        let st = styles.removeValue(forKey: id)
        titles.removeValue(forKey: id)
        menuContext.removeValue(forKey: id)
        Mist.shared.clearChoices(id: id)
        if p.isVisible && (st?.glass ?? true) { Stage.shared.shatter(rect: p.cgFrame.insetBy(dx: Cards.feather + 6, dy: Cards.feather + 6)) }
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.18
            p.animator().alphaValue = 0
        }) { p.orderOut(nil) }
    }

    /// Everything on screen, whoever put it there (a task, a connector, the updater): the brain sees this list.
    func list() -> [[String: Any]] {
        panels.compactMap { id, p in
            guard p.isVisible else { return nil }
            var d: [String: Any] = ["id": id, "title": titles[id] ?? ""]
            if let dock = docks[id] { d["tucked"] = dock.tucked }
            return d
        }.sorted { ($0["id"] as? String ?? "") < ($1["id"] as? String ?? "") }
    }

    /// Close every card (or every card but `keep`) and tell whoever owns them, as if the user had flicked each away.
    func closeAll(except keep: Set<String> = []) {
        for id in Array(panels.keys) where !keep.contains(id) {
            close(id)
            onClosed?(id)
        }
    }

    private func firstPlacement(_ id: String, _ p: GlassPanel) {
        guard !placed.contains(id) else { return }
        placed.insert(id)
        let st = styles[id] ?? CardStyle([:])
        if let r = pendingRestore.removeValue(forKey: id), !st.fullscreen {   // back after a restart: where it was
            let size = p.frame.size
            p.place(topLeft: Cards.clamp(r.origin, size: size, near: CGRect(origin: r.origin, size: size)), size: size)
            p.ignoresMouseEvents = !st.interactive
            p.js("GenieUI.reveal()")
            if r.tucked {   // straight back into its edge stack, in its old place, never shown on the way
                p.alphaValue = 0
                p.orderFrontRegardless()
                tuckNow(id, toRight: r.right, rank: Double(r.slot))
                return
            }
            p.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.4
                p.animator().alphaValue = 1
            }
            if !r.byHand { armDock(id) }   // a card the user had placed by hand stays put, as before
            return
        }
        if !st.fullscreen {
            let size = p.frame.size
            let want = st.origin(size: size, anchor: anchors[id]) ?? placement(for: id, size: size)
            p.place(topLeft: Cards.clamp(want, size: size, near: anchors[id]), size: size)
        }
        // Glass cards crystallize out of the dust; free-form widgets and canvases simply fade in.
        if st.glass { Stage.shared.mosaic(id, rect: p.cgFrame.insetBy(dx: Cards.feather, dy: Cards.feather), hold: 0.5) }
        DispatchQueue.main.asyncAfter(deadline: .now() + (st.glass ? 0.36 : 0.05)) {
            guard self.panels[id] === p else { return }
            p.ignoresMouseEvents = !st.interactive
            p.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.32
                ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.16, 1, 0.3, 1)
                p.animator().alphaValue = 1
            }
            p.js("GenieUI.reveal()")
            self.armDock(id)
        }
    }

    // MARK: Canvas fetch (loopback only)

    /// A card's embedded HTML asked to fetch a local URL. The request is made here — no CORS, and the card keeps its
    /// sandbox. Only loopback hosts; 10 s timeout; the body comes back as text (≤ 200 KB).
    private func cardFetch(_ cid: String, _ m: [String: Any], _ p: GlassPanel) {
        let id = m.num("id") ?? 0
        let raw = m.str("url") ?? ""
        let method = (m.str("method") ?? "GET").uppercased()
        let url: URL
        switch CardSources.resolve(raw, services: CardSources.shared.services) {   // this Mac only; svc://name → its port
        case .success(let u): url = u
        case .failure(let r): p.call("GenieUI.fetchResult", ["id": id, "error": r.why]); return
        }
        var req = URLRequest(url: url, timeoutInterval: 10)
        req.httpMethod = method
        if let h = m["headers"] as? [String: String] {
            for (k, v) in h { req.setValue(v, forHTTPHeaderField: k) }
        }
        if let body = m.str("body") { req.httpBody = body.data(using: .utf8) }
        URLSession.shared.dataTask(with: req) { [weak self, weak p] data, resp, err in
            DispatchQueue.main.async {
                guard let self, let p else { return }
                if let err {
                    p.call("GenieUI.fetchResult", ["id": id, "error": err.localizedDescription])
                    Log.warn("card \(cid) fetch \(method) \(url.absoluteString) failed: \(err.localizedDescription)")
                    return
                }
                let http = resp as? HTTPURLResponse
                var headers: [String: String] = [:]
                http?.allHeaderFields.forEach { k, v in
                    if let k = k as? String, let v = v as? String { headers[k.lowercased()] = v }
                }
                let bytes = (data ?? Data()).prefix(200_000)
                let text = String(decoding: bytes, as: UTF8.self)
                p.call("GenieUI.fetchResult", ["id": id, "status": http?.statusCode ?? 0, "headers": headers, "body": text])
            }
        }.resume()
    }

    // MARK: Dock — tuck into the screen edge, pop out on hover

    /// Reads the card's dock mode from its spec: `tuck` (default; show `tuck_after` s, then tuck into the nearest
    /// screen edge and pop out while hovered), `stay` (never tuck), `discard` (close after `tuck_after` s).
    private func armDock(_ id: String) {
        guard let st = styles[id], let p = panels[id] else { return }
        switch st.dock {
        case "tuck":
            let now = CACurrentMediaTime()
            if var d = docks[id] {
                if !d.tucked { d.home = p.topLeft }
                d.notBefore = now + st.tuckAfter
                d.outsideSince = nil
                docks[id] = d
                if d.tucked { popOut(id) }
            } else {
                docks[id] = Dock(home: p.topLeft, sliver: .zero, tucked: false,
                                 notBefore: now + st.tuckAfter, outsideSince: nil, readyAt: 0, gen: 0)
            }
            startDockWatch()
        case "discard":
            discardTimers[id]?.invalidate()
            discardTimers[id] = Timer.scheduledTimer(withTimeInterval: st.tuckAfter, repeats: false) { [weak self] _ in
                self?.close(id, mode: "dissolve")
                self?.onClosed?(id)
            }
        default:
            if docks[id]?.tucked == true { popOut(id) }
            undock(id)
            discardTimers.removeValue(forKey: id)?.invalidate()
        }
    }

    private func dockTick() {
        guard !docks.isEmpty else { dockWatch?.invalidate(); dockWatch = nil; return }
        stackHover()
        let m = Geo.mouse(), now = CACurrentMediaTime()
        for cid in Array(docks.keys) {
            guard var d = docks[cid], let p = panels[cid] else { continue }
            if d.tucked { continue }   // popping out is stackHover's business
            guard now >= d.notBefore else { continue }
            if p.isKeyWindow || keeps(cid, p, m) {   // being read or typed into: it waits
                d.outsideSince = nil
            } else if let since = d.outsideSince {
                if now - since > (d.byHover ? 0.45 : 0.9) { docks[cid] = d; tuck(cid); continue }
            } else {
                d.outsideSince = now
            }
            docks[cid] = d
        }
    }

    /// The pointer keeps a card out while it is on the card, or — for a card of a stack — on that card's own tab.
    /// On another tab of the same stack it doesn't: that one is the card wanted now.
    private func keeps(_ id: String, _ p: GlassPanel, _ m: CGPoint) -> Bool {
        if let s = stackOf[id].flatMap({ stacks[$0] }) {
            if let under = s.id(at: m) { return under == id }
            return p.cgFrame.insetBy(dx: Cards.feather - 10, dy: Cards.feather - 10).contains(m)
        }
        return p.cgFrame.insetBy(dx: -8, dy: -8).contains(m)
    }

    /// Sweeping along a stack: the card whose tab is under the pointer pops out (after a short dwell, so a quick sweep
    /// doesn't flash every card on the way), and the others of that stack fold back in. Runs on every mouse move.
    private func stackHover() {
        guard !stacks.isEmpty else { return }
        let m = Geo.mouse(), now = CACurrentMediaTime()
        for s in stacks.values {
            let under = s.id(at: m)
            if under != s.hoverId {
                s.hoverId = under
                s.hoverSince = now
                if under != nil {
                    DispatchQueue.main.asyncAfter(deadline: .now() + Self.dwell + 0.01) { [weak self] in self?.stackHover() }
                }
            }
            guard let u = under else { continue }
            for other in s.ids where other != u {
                if let d = docks[other], !d.tucked, panels[other]?.isKeyWindow != true { tuck(other, quick: true) }
            }
            if let d = docks[u], d.tucked, now >= d.readyAt, now - s.hoverSince >= Self.dwell { popOut(u, byHover: true) }
        }
    }
    private static let dwell: CFTimeInterval = 0.06

    private func startDockWatch() {
        guard dockWatch == nil else { return }
        dockWatch = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in self?.dockTick() }
    }

    /// Mouse moves drive the stacks (a 10 Hz timer is too slow to follow a hand sweeping along them).
    private func watchMoves(_ on: Bool) {
        if !on { moveMonitors.forEach { NSEvent.removeMonitor($0) }; moveMonitors.removeAll(); return }
        guard moveMonitors.isEmpty else { return }
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged]
        if let g = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in self?.stackHover() }) {
            moveMonitors.append(g)
        }
        if let l = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] e in self?.stackHover(); return e }) {
            moveMonitors.append(l)
        }
    }

    /// The card leaves docking for good (dragged, pinned, centred, closed): out of its stack too.
    private func undock(_ id: String) {
        docks.removeValue(forKey: id)
        guard let key = stackOf.removeValue(forKey: id), let s = stacks[key] else { return }
        s.remove(id)
        if s.isEmpty {
            stacks.removeValue(forKey: key)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self, weak s] in   // after the tab slid away
                guard let self, let s, self.stacks[key] !== s else { return }
                s.close()
            }
        }
        if stacks.isEmpty { watchMoves(false) }
    }

    /// The stack of this display edge, made when the first card tucks there (it starts level with that card).
    private func stack(screen: NSScreen, toRight: Bool, near f: CGRect) -> EdgeStack {
        let sf = Geo.toCG(screen.frame)
        let key = "\(Int(sf.minX)),\(Int(sf.minY)),\(Int(sf.width))x\(Int(sf.height)):\(toRight ? "R" : "L")"
        if let s = stacks[key] { return s }
        let s = EdgeStack(key: key, screenFrame: sf, vis: Geo.visibleFrame(of: screen), toRight: toRight,
                          anchorTop: f.midY - StackLayout.tabH / 2)
        stacks[key] = s
        watchMoves(true)
        return s
    }

    /// Where a stacked card shows when it is out: beside its tab, fully on screen.
    private func slotHome(_ id: String, size: CGSize) -> CGPoint? {
        guard let s = stackOf[id].flatMap({ stacks[$0] }), let o = s.cardOrigin(of: id, size: size) else { return nil }
        return Cards.clamp(o, size: size, near: CGRect(origin: o, size: size))
    }

    /// Tuck: the card slides into its place in the edge stack and fades away (the window is hidden, not parked off
    /// screen); its tab stays in the stack. A card already in a stack goes back to its own place.
    private func tuck(_ id: String, quick: Bool = false, side: Bool? = nil, rank: Double? = nil) {
        guard var d = docks[id], !d.tucked, let p = panels[id] else { return }
        let f = p.cgFrame
        let s: EdgeStack
        if let existing = stackOf[id].flatMap({ stacks[$0] }) {
            s = existing
        } else {
            guard let screen = Geo.screen(containing: CGPoint(x: f.midX, y: f.midY)) else { return }
            let screenFrame = Geo.toCG(screen.frame)      // the physical edge, flush against the display
            guard screenFrame.intersects(f) else { return }
            let toRight: Bool
            switch side.map({ $0 ? "right" : "left" }) ?? Prefs.cardDockSide {
            case "left": toRight = false
            case "right": toRight = true
            default: toRight = (screenFrame.maxX - f.maxX) <= (f.minX - screenFrame.minX)
            }
            s = stack(screen: screen, toRight: toRight, near: f)
            s.add(id, color: accent(for: id), rank: rank)
            stackOf[id] = s.key
        }
        s.setOut(id, false)
        d.gen += 1
        let gen = d.gen
        d.tucked = true
        d.byHover = false
        d.outsideSince = nil
        d.sliver = s.band(of: id) ?? .zero
        d.readyAt = CACurrentMediaTime() + (quick ? 0.12 : 0.42)
        let home = slotHome(id, size: p.targetSize) ?? f.origin
        d.home = home
        docks[id] = d
        // The card slides toward the edge, level with its place in the stack, and fades out.
        var target = CGRect(origin: home, size: p.targetSize)
        target.origin.x += s.toRight ? 26 : -26
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = quick ? 0.16 : 0.28
            ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.4, 0, 1, 1)
            p.animator().setFrame(Geo.toAppKit(target), display: true)
            p.animator().alphaValue = 0
        }, completionHandler: { [weak self, weak p] in
            DispatchQueue.main.async {
                guard let self, let p, self.panels[id] === p, let d = self.docks[id],
                      d.tucked, d.gen == gen else { return }
                p.orderOut(nil)
                p.place(topLeft: d.home)   // a quiet update may have changed the size during the slide
                p.alphaValue = 1
            }
        })
        if !quick { Log.info("card \(id) tucked to the \(s.toRight ? "right" : "left") edge (\(s.ids.count) in the stack)") }
        sessionDirty()
        Stage.shared.wake()
    }

    /// Pop: the card slides out of the edge, level with its tab (which stays, lit, while the card is out).
    private func popOut(_ id: String, byHover: Bool = false) {
        guard var d = docks[id], d.tucked, let p = panels[id] else { return }
        d.gen += 1
        d.tucked = false
        d.byHover = byHover
        d.outsideSince = nil
        d.notBefore = CACurrentMediaTime() + (byHover ? 0 : 0.6)
        // Use the latest page measurement even when reversing an unfinished tuck.
        let size = p.targetSize
        let s = stackOf[id].flatMap { stacks[$0] }
        d.home = slotHome(id, size: size) ?? Cards.clamp(d.home, size: size, near: CGRect(origin: d.home, size: size))
        docks[id] = d
        s?.setOut(id, true)
        let home = Geo.toAppKit(CGRect(origin: d.home, size: size))
        var from = home
        if let s {
            from.origin.x += s.toRight ? 26 : -26
        } else if let screen = Geo.screen(containing: CGPoint(x: d.home.x + size.width / 2, y: d.home.y + size.height / 2)) {
            from.origin.x += (d.home.x + size.width / 2) > Geo.toCG(screen.frame).midX ? 26 : -26
        }
        p.setFrame(from, display: false)
        p.alphaValue = 0
        p.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = byHover ? 0.22 : 0.28
            ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.16, 1, 0.3, 1)
            p.animator().setFrame(home, display: true)
            p.animator().alphaValue = 1
        }
        p.topLeft = d.home
        Stage.shared.userActivity()
        sessionDirty()
    }

    private func accent(for id: String) -> NSColor {
        switch styles[id]?.tone ?? "" {
        case "ok": return NSColor(calibratedRed: 0.37, green: 0.90, blue: 0.78, alpha: 1)
        case "warn": return NSColor(calibratedRed: 1.0, green: 0.71, blue: 0.54, alpha: 1)
        case "danger": return NSColor(calibratedRed: 1.0, green: 0.43, blue: 0.43, alpha: 1)
        default: return NSColor(calibratedRed: 0.49, green: 0.55, blue: 1.0, alpha: 1)
        }
    }

    /// Orbit placement next to the anchor, or the right-hand shelf.
    private func placement(for id: String, size: CGSize) -> CGPoint {
        let f = Cards.feather
        let anchor = anchors[id]
        // No anchor → Genie's home display, so the card sits on the same screen as the subtitle and its chips.
        let screen = anchor.flatMap { Geo.screen(for: $0.width > 0 ? $0 : $0.insetBy(dx: -1, dy: -1)) } ?? NSScreen.screens[0]
        let vis = Geo.visibleFrame(of: screen)
        let bw = size.width - 2 * f, bh = size.height - 2 * f        // the card itself, without its feather
        var p: CGPoint
        if let a = anchor?.intersection(vis), !a.isNull, a.width > 0 {
            // beside the thing it is about: right of it, else left of it, else over its right edge; top-aligned,
            // but lifted when it would run past the bottom
            let gap: CGFloat = 14
            let x: CGFloat
            if a.maxX + gap + bw <= vis.maxX - 8 { x = a.maxX + gap }
            else if a.minX - gap - bw >= vis.minX + 8 { x = a.minX - gap - bw }
            else { x = vis.maxX - 8 - bw }
            let y = min(a.minY, vis.maxY - 8 - bh)
            p = CGPoint(x: x - f, y: y - f)
        } else {
            p = CGPoint(x: vis.maxX - bw - 10 - f, y: vis.minY + 10 - f)
        }
        // Avoid other visible cards: slide down past them.
        let others = panels.filter { $0.key != id && placed.contains($0.key) && $0.value.isVisible }.map { $0.value.cgFrame }
        var r = CGRect(origin: p, size: size)
        for _ in 0..<8 {
            guard let hit = others.first(where: { $0.insetBy(dx: f, dy: f).intersects(r.insetBy(dx: f, dy: f)) }) else { break }
            r.origin.y = hit.maxY - 2 * f + 10
        }
        return Cards.clamp(r.origin, size: size, near: vis)
    }
}

// MARK: - Card services (docs/02 §7.13)

extension Cards {
    /// genie-core says where the card services listen: svc:// in sources, canvas fetches and images goes there.
    func setServices(_ m: [String: String]) {
        guard m != CardSources.shared.services else { return }
        CardSources.shared.services = m
        CardSources.shared.servicesChanged()
        for p in panels.values { p.call("GenieUI.services", m) }
    }

    /// Which services the cards on screen use (spec.services, and any svc://name in the spec): genie-core runs those
    /// and stops the others after a while. Sent when it changes, and with `force` (genie-core just connected).
    func reportServices(force: Bool = false) {
        servicesTimer?.invalidate()
        servicesTimer = Timer.scheduledTimer(withTimeInterval: force ? 0 : 0.5, repeats: false) { [weak self] _ in
            guard let self else { return }
            var names = Set<String>()
            for (id, spec) in self.shownSpecs where self.panels[id] != nil {
                for n in (spec["services"] as? [Any]) ?? [] { names.insert("\(n)".lowercased()) }
                if let data = try? JSONSerialization.data(withJSONObject: spec), let text = String(data: data, encoding: .utf8) {
                    let rx = try? NSRegularExpression(pattern: "svc://([a-z0-9][a-z0-9-]{0,39})", options: [.caseInsensitive])
                    for m in rx?.matches(in: text, range: NSRange(text.startIndex..., in: text)) ?? [] {
                        if let r = Range(m.range(at: 1), in: text) { names.insert(text[r].lowercased()) }
                    }
                }
            }
            guard force || names != self.usedServices else { return }
            self.usedServices = names
            Bridge.shared.emit("services.used", ["names": Array(names).sorted()])
        }
    }
}

// MARK: - Status for the AI (docs/02 §7.11)

extension Cards {
    /// Read one live WebView. Never substitute a stored spec or a previous render's receipt.
    func read(_ id: String, offset: Int, preview: Bool, done: @escaping ([String: Any]) -> Void) {
        let member = memberOf[id], owner = member ?? id
        let missing: [String: Any] = ["id": id, "shown": false]
        guard let panel = panels[owner], let version = renderIDs[owner] else { done(missing); return }
        panel.web.callAsyncJavaScript("return window.GenieUI?.readCard(member, offset, preview)",
                                      arguments: ["member": member == nil ? "" : id, "offset": offset,
                                                  "preview": preview && Prefs.eyes], in: nil, in: .page) { result in
            guard !Router.screenLocked, self.panels[owner] === panel, self.memberOf[id] == member else {
                done(missing); return
            }
            guard self.renderIDs[owner] == version, case .success(let value) = result,
                  var receipt = value as? [String: Any], receipt.str("renderID") == version else {
                done(["id": id, "shown": true, "pending": true]); return
            }
            receipt.removeValue(forKey: "renderID")
            receipt["id"] = id
            receipt["shown"] = true
            receipt["state"] = member != nil ? "in_collection" : self.docks[id]?.tucked == true ? "tucked" : self.pins.contains(id) ? "pinned" : "shown"
            let canPreview = receipt.removeValue(forKey: "canPreview") as? Bool == true
            guard preview, canPreview, Prefs.eyes, member == nil, self.placed.contains(id),
                  receipt.int("pendingCanvas") == 0 else { done(receipt); return }
            // Only this WebView, never the whole desktop or other members of a collection.
            self.status(id, snapshot: true) { status in
                guard !Router.screenLocked, self.panels[id] === panel, self.renderIDs[id] == version else {
                    done(missing); return
                }
                if Prefs.eyes { receipt["preview"] = status.str("snapshot") }
                done(receipt)
            }
        }
    }

    /// Is the card there, how does it sit, and what happened inside it (errors, requests, sources); with `snapshot`,
    /// a PNG of the card itself (the page, not the screen — no screen-recording permission involved).
    func status(_ id: String, snapshot: Bool, done: @escaping ([String: Any]) -> Void) {
        let inCollection = memberOf[id]
        guard let p = panels[id] ?? inCollection.flatMap({ panels[$0] }) else {
            done(["id": id, "shown": false, "note": "没有这张卡片（关掉了，或者 id 不对）"])
            return
        }
        var d: [String: Any] = ["id": id, "shown": true, "title": titles[id] ?? ""]
        if let c = inCollection { d["in_collection"] = collections[c]?.name ?? c }
        let dk = docks[id]
        d["state"] = inCollection != nil ? "in_collection" : dk?.tucked == true ? "tucked" : pins.contains(id) ? "pinned" : "shown"
        let f = p.cgFrame.insetBy(dx: Cards.feather, dy: Cards.feather)
        d["size"] = ["w": Int(f.width), "h": Int(f.height)]
        if let hl = health[id] { d["health"] = hl }
        guard snapshot, inCollection == nil else { done(d); return }
        let cfg = WKSnapshotConfiguration()
        cfg.rect = p.web.bounds.insetBy(dx: p.feather, dy: p.feather)
        cfg.snapshotWidth = NSNumber(value: Double(min(cfg.rect.width, 900)))
        let dark = p.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        p.web.takeSnapshot(with: cfg) { img, _ in
            if let img, let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil),
               let ctx = CGContext(data: nil, width: cg.width, height: cg.height, bitsPerComponent: 8, bytesPerRow: 0,
                                   space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) {
                // the glass is the window's material, not the page: lay the page on the card colour so it reads
                ctx.setFillColor(dark ? CGColor(srgbRed: 0.105, green: 0.11, blue: 0.135, alpha: 1) : CGColor(srgbRed: 0.955, green: 0.955, blue: 0.965, alpha: 1))
                ctx.fill(CGRect(x: 0, y: 0, width: cg.width, height: cg.height))
                ctx.draw(cg, in: CGRect(x: 0, y: 0, width: cg.width, height: cg.height))
                if let out = ctx.makeImage(), let png = NSBitmapImageRep(cgImage: out).representation(using: .png, properties: [:]) {
                    d["snapshot"] = png.base64EncodedString()
                }
            }
            done(d)
        }
    }
}

// MARK: - Session (docs/02 §7.10): the cards come back after a restart

extension Cards {
    /// Something about the cards changed: write the session a moment later (once for a burst of changes).
    func sessionDirty() {
        sessionTimer?.invalidate()
        sessionTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: false) { [weak self] _ in self?.saveSession() }
    }

    /// Every card worth bringing back, in the order they came up: what it holds, where it is, its hand-made size,
    /// pinned, tucked (and on which edge, in which place of the stack), placed by hand; plus the collections.
    /// Not kept: task progress and question cards (spec.transient), full-screen canvases, cards that close by
    /// themselves (ttl, dock discard). The notices card keeps only its place: genie-core keeps its entries.
    func sessionSnapshot() -> [String: Any] {
        var cards: [[String: Any]] = []
        for id in openOrder {
            guard let p = panels[id], let st = styles[id] else { continue }
            if st.fullscreen || st.ttl != nil || st.dock == "discard" { continue }
            let spec = liveSpecs[id]
            if (spec?["transient"] as? Bool) == true { continue }
            var c: [String: Any] = ["id": id]
            if id != Cards.noticesId {
                guard let spec, JSONSerialization.isValidJSONObject(spec) else { continue }
                c["spec"] = spec
            }
            if let r = pendingRestore[id] {   // still on its way back: write it as it is meant to come back
                c["x"] = Double(r.origin.x); c["y"] = Double(r.origin.y)
                if let us = r.size { c["uw"] = Double(us.width); c["uh"] = Double(us.height) }
                if r.tucked { c["tucked"] = true; c["slot"] = r.slot; if let rt = r.right { c["right"] = rt } }
                if pins.contains(id) { c["pinned"] = true }
                if r.byHand { c["byHand"] = true }
                cards.append(c)
                continue
            }
            let d = docks[id]
            let tucked = d?.tucked == true
            let origin = tucked ? d!.home : p.topLeft
            c["x"] = Double(origin.x); c["y"] = Double(origin.y)
            if let us = userSizes[id] { c["uw"] = Double(us.width); c["uh"] = Double(us.height) }
            if tucked, let s = stackOf[id].flatMap({ stacks[$0] }) {
                c["tucked"] = true
                c["right"] = s.toRight
                c["slot"] = s.ids.firstIndex(of: id) ?? 0
            }
            if pins.contains(id) { c["pinned"] = true }
            if d == nil && st.dock == "tuck" && !pins.contains(id) { c["byHand"] = true }   // dragged: it stays where it was put
            cards.append(c)
        }
        let kept = Set(cards.compactMap { $0["id"] as? String })
        let cols: [[String: Any]] = collections.values.filter { kept.contains($0.id) }.map {
            ["id": $0.id, "name": $0.name, "order": $0.order, "members": $0.members]
        }
        return ["v": 1, "at": Date().timeIntervalSince1970, "counter": counter, "cards": cards, "collections": cols,
                "memberOf": memberOf.filter { kept.contains($0.value) }, "origins": origins]
    }

    func saveSession() {
        sessionTimer?.invalidate()
        sessionTimer = nil
        guard Prefs.restoreCards else { try? FileManager.default.removeItem(at: sessionURL); return }
        let snap = sessionSnapshot()
        guard JSONSerialization.isValidJSONObject(snap),
              let data = try? JSONSerialization.data(withJSONObject: snap) else { Log.warn("cards session: not JSON"); return }
        do {
            try data.write(to: sessionURL, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: sessionURL.path)
        } catch {
            Log.warn("cards session: \(error.localizedDescription)")
        }
    }

    /// Action cards are usually one-shot task output. Unless the user pinned one, do not resurrect it after a
    /// restart. Otherwise an old link/button card can pop out of the edge stack later and cover the desktop.
    private func hasActionBlock(_ value: Any?) -> Bool {
        for block in (value as? [[String: Any]]) ?? [] {
            if block.str("type") == "actions" { return true }
            if hasActionBlock(block["blocks"]) { return true }
        }
        return false
    }

    private func shouldRestoreSessionCard(_ card: [String: Any]) -> Bool {
        if card["pinned"] as? Bool == true { return true }
        guard let spec = card.dict("spec") else { return true }
        return !hasActionBlock(spec["blocks"])
    }

    /// At launch: bring the last session's cards back. Tucked ones go straight into their stacks (in their old
    /// order), the others appear where they were; collections and where-it-came-from come back too. New cards get
    /// ids after the restored ones (c_N never collides).
    func restoreSession() {
        guard Prefs.restoreCards, let data = try? Data(contentsOf: sessionURL),
              let d = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return }
        let cards = (d["cards"] as? [[String: Any]]) ?? []
        var maxN = (d["counter"] as? Int) ?? 0
        for c in cards {
            if let id = c.str("id"), id.hasPrefix("c_"), let n = Int(id.dropFirst(2)) { maxN = max(maxN, n) }
            if let id = c.str("id"), id.hasPrefix("col."), let n = Int(id.dropFirst(4)) { collectionSeq = max(collectionSeq, n) }
        }
        counter = max(counter, maxN)
        for c in (d["collections"] as? [[String: Any]]) ?? [] {
            guard let id = c.str("id") else { continue }
            collections[id] = CardCollection(id: id, name: c.str("name") ?? "卡片集合", order: (c["order"] as? [String]) ?? [],
                                             members: (c["members"] as? [String: [String: Any]]) ?? [:])
        }
        memberOf = (d["memberOf"] as? [String: String]) ?? [:]
        origins = (d["origins"] as? [String: String]) ?? [:]
        // shown ones first, then the tucked ones in their stack order (so each stack comes back in the same order)
        let shown = cards.filter { ($0["tucked"] as? Bool) != true }
        let tucked = cards.filter { ($0["tucked"] as? Bool) == true }.sorted { (($0["slot"] as? Int) ?? 0) < (($1["slot"] as? Int) ?? 0) }
        var n = 0
        var skipped = false
        for c in shown + tucked {
            guard let id = c.str("id") else { continue }
            if !shouldRestoreSessionCard(c) {
                skipped = true
                Log.info("cards session: skipped unpinned action card \(id)")
                continue
            }
            let uw = c.num("uw") ?? 0, uh = c.num("uh") ?? 0
            pendingRestore[id] = Restore(origin: CGPoint(x: c.num("x") ?? 0, y: c.num("y") ?? 0),
                                         size: uw > 0 || uh > 0 ? CGSize(width: uw, height: uh) : nil,
                                         tucked: (c["tucked"] as? Bool) == true, right: c["right"] as? Bool,
                                         byHand: (c["byHand"] as? Bool) == true, slot: (c["slot"] as? Int) ?? 0)
            if (c["pinned"] as? Bool) == true { pins.insert(id) }
            if let spec = c.dict("spec") { show(id: id, spec: spec, anchor: nil); n += 1 }   // the notices card: genie-core shows it
        }
        if skipped { saveSession() }
        if !cards.isEmpty { Log.info("cards session: \(n) cards back (\(tucked.count) tucked)") }
    }
}

// MARK: - Collections (docs/02 §7.9)

/// A card whose entries are other cards, folded. The notices card (cx.notices) is the one genie-core keeps; the user
/// makes the others (右键 › 收进卡片集合 › 新建集合…). A card in a collection keeps its id: its owner can still update,
/// patch or close it (Cards.show / patch / close route to the entry), and its buttons still reach its owner.
struct CardCollection {
    let id: String                       // the collection card's id, col.N
    var name: String
    var order: [String] = []             // member card ids, newest first
    var members: [String: [String: Any]] = [:]   // member id → its spec without blocks (kind, style, tone…) for popping out
}

extension Cards {
    static let noticesId = "cx.notices"
    var collectionList: [CardCollection] { collections.values.sorted { $0.name < $1.name } }
    func isCollection(_ id: String) -> Bool { id == Cards.noticesId || collections[id] != nil }
    /// Cards that can go into a collection: ordinary cards, not widgets / canvases on the whole screen, not collections.
    func collectable(_ id: String) -> Bool {
        guard let st = styles[id], !st.fullscreen, st.kind != "widget", !isCollection(id) else { return false }
        return panels[id] != nil
    }

    /// Put a card into a collection: `target` = "notices" (only for a card that came out of it), a collection id, or
    /// "new" (asks for a name). The page hands over what the card holds now.
    func collect(_ cid: String, into target: String) {
        guard let p = panels[cid] else { return }
        p.web.evaluateJavaScript("JSON.stringify(GenieUI.currentSpec ? GenieUI.currentSpec() : null)") { [weak self] v, _ in
            guard let self, let s = v as? String, let data = s.data(using: .utf8),
                  let spec = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return }
            if target == "new" {
                DispatchQueue.main.async {   // after the menu has closed
                    guard let name = Cards.askCollectionName() else { return }
                    self.collect(cid, spec: spec, into: self.newCollection(name), near: p.cgFrame)
                }
            } else {
                self.collect(cid, spec: spec, into: target, near: p.cgFrame)
            }
        }
    }

    private func collect(_ cid: String, spec: [String: Any], into target: String, near: CGRect) {
        let title = spec.str("title") ?? titles[cid] ?? "卡片"
        let blocks = spec["blocks"] ?? []
        if target == "notices" {   // back where it came from: genie-core puts the entry back into its card
            guard origins[cid] == "notices" else { return }
            onAction?(Cards.noticesId, ["restore": ["title": title, "blocks": blocks]], nil)
            origins.removeValue(forKey: cid)
            closePanel(cid)
            return
        }
        guard var col = collections[target] else { return }
        var keep = spec; keep.removeValue(forKey: "blocks")
        col.members[cid] = keep
        col.order.removeAll { $0 == cid }
        col.order.insert(cid, at: 0)
        collections[target] = col
        memberOf[cid] = target
        let member: [String: Any] = ["id": cid, "title": title, "blocks": blocks, "meta": Cards.clock()]
        if let cp = panels[target] {
            cp.call("GenieUI.collect", ["add": member])
            armDockPublic(target)
        } else {
            show(id: target, spec: collectionSpec(col.name, first: member), anchor: near)
        }
        closePanel(cid)
        Stage.shared.ember.play(.nod)
        Log.info("card \(cid) went into collection \(target) (\(col.name))")
    }

    /// A plugin's card set (docs/11 §5, genie-core `cards.preset_place`): its cards become saved cards (the user's own
    /// copies from an earlier time stay as they are), then go on the desktop — several in one collection named after the
    /// set. From then on they are ordinary saved cards: tucked, pinned, restored after a restart like any other.
    func placePreset(_ p: [String: Any]) throws -> [String: Any] {
        guard let origin = p.str("origin"), origin.hasPrefix("plugin:"), let list = p["cards"] as? [[String: Any]] else {
            throw HandsError.bad("origin (plugin:…) and cards required")
        }
        let r = SavedCards.shared.importPreset(origin: origin, cards: list)
        var shown: [String] = []
        if p.bool("show") ?? true {
            for id in r.ids where restore(saved: id) { shown.append("saved.\(id)") }
            if p.bool("collection") ?? false, shown.count > 1 {
                let fresh = shown.filter { memberOf[$0] == nil }
                if fresh.count > 1 {
                    let col = newCollection(p.str("title") ?? "卡片集合")
                    for cid in fresh.reversed() {
                        guard let panel = panels[cid], let spec = shownSpecs[cid] else { continue }
                        collect(cid, spec: spec, into: col, near: panel.cgFrame)
                    }
                    shown = [col]
                }
            }
        }
        Log.info("card set \(origin): \(r.added) new of \(r.ids.count)")
        return ["ids": r.ids, "added": r.added, "shown": shown]
    }

    /// An uninstalled plugin's card sets (genie-core `cards.preset_remove`): their saved cards and windows go.
    func removePresets(prefix: String) -> Int {
        let gone = SavedCards.shared.removeOrigin(prefix: prefix)
        for id in gone where panels["saved.\(id)"] != nil { close("saved.\(id)") }
        return gone.count
    }

    @discardableResult
    func newCollection(_ name: String) -> String {
        collectionSeq += 1
        let id = "col.\(collectionSeq)"
        collections[id] = CardCollection(id: id, name: name)
        return id
    }

    private func collectionSpec(_ name: String, first: [String: Any]) -> [String: Any] {
        var f = first
        f["type"] = "fold"; f["open"] = true; f["member"] = true; f["detach"] = true; f["max_height"] = 300
        return ["kind": "panel", "title": name, "meta": "1 张", "sigil": "stack", "collection": true, "chips": false,
                "dock": "tuck", "tuck_after": 12, "style": ["max_height": "62%"], "blocks": [f]]
    }

    /// An entry came out of a collection (its ↗, or 右键 › 单独显示): it is a card of its own again, beside the collection.
    func detach(from col: String, _ m: [String: Any]) {
        guard let mid = m.str("id") else { return }
        let near = panels[col]?.cgFrame
        if col == Cards.noticesId {   // out of the notices card: a card that remembers where it came from
            let id = "notice.\(mid)"
            origins[id] = "notices"
            show(id: id, spec: ["kind": "panel", "title": m.str("title") ?? "通知", "meta": m.str("meta") ?? "", "blocks": m["blocks"] ?? [],
                                "sigil": "mail", "tuck_after": 20, "source": [["label": "来自通知"]]], anchor: near)
            onAction?(Cards.noticesId, ["notice": mid, "detached": true], nil)   // genie-core takes the entry out
            return
        }
        var spec: [String: Any] = ["kind": "panel"]
        if var c = collections[col] {
            spec = c.members.removeValue(forKey: mid) ?? spec
            c.order.removeAll { $0 == mid }
            collections[col] = c
            memberOf.removeValue(forKey: mid)
            if c.order.isEmpty { closeCollection(col) }
        }
        spec["title"] = m.str("title") ?? spec["title"]
        spec["blocks"] = m["blocks"] ?? []
        if spec["tuck_after"] == nil { spec["tuck_after"] = 20 }
        show(id: mid, spec: spec, anchor: near)
    }

    /// The entry's × in a collection: that card is closed (its owner is told, as if its own × was pressed).
    func memberClosed(in col: String, _ id: String) {
        guard var c = collections[col] else { return }
        c.members.removeValue(forKey: id)
        c.order.removeAll { $0 == id }
        collections[col] = c
        memberOf.removeValue(forKey: id)
        origins.removeValue(forKey: id)
        onClosed?(id)
        if c.order.isEmpty { closeCollection(col) }
    }

    /// Every entry out as its own card (右键 › 全部拆开).
    func detachAll(_ col: String) {
        panels[col]?.js("(GenieUI.currentSpec()||{blocks:[]}).blocks.filter(b=>b&&b.type==='fold'&&b.detach).map(b=>b.id).forEach(id=>GenieUI.detachFold(id))")
    }

    private func closeCollection(_ col: String) {
        collections.removeValue(forKey: col)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in self?.closePanel(col) }
    }

    private static func clock() -> String {
        let f = DateFormatter(); f.dateFormat = "HH:mm"; return f.string(from: Date())
    }

    static func askCollectionName() -> String? {
        let a = NSAlert()
        a.messageText = "新建卡片集合"
        a.informativeText = "把卡片收进一张集合卡里，一条一条折叠着放。给它起个名字："
        let f = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        f.placeholderString = "比如：今天的事、项目 A"
        a.accessoryView = f
        a.addButton(withTitle: "创建")
        a.addButton(withTitle: "取消")
        a.window.initialFirstResponder = f
        NSApp.activate(ignoringOtherApps: true)
        guard a.runModal() == .alertFirstButtonReturn else { return nil }
        let n = f.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        return n.isEmpty ? "卡片集合" : String(n.prefix(30))
    }
}

/// What a card spec asks of its window: chrome, size class, placement, clickability, lifetime.
struct CardStyle {
    var kind: String
    var glass: Bool
    var fullscreen: Bool
    var interactive: Bool
    var ttl: Double?
    var radius: Double?
    var at: CGPoint?
    var align: String?
    /// The card's tone (neutral / ok / warn / danger), used for the edge tab's light.
    var tone: String
    /// tuck (default) | stay | discard — see Cards.armDock
    var dock: String
    /// Takes keyboard focus when clicked: cards with inputs, checklists or canvases (spec.focusable overrides).
    var focusable: Bool
    /// Seconds the card stays out before tucking (or being discarded).
    var tuckAfter: Double

    init(_ spec: [String: Any]) {
        kind = spec.str("kind") ?? "panel"
        let st = spec.dict("style") ?? [:]
        fullscreen = kind == "fullscreen"
        let free = kind == "widget" || fullscreen
        let bg = st.str("background") ?? (free ? "none" : "glass")
        glass = bg == "glass"
        interactive = spec.bool("interactive") ?? !free
        ttl = spec.num("ttl") ?? (fullscreen ? 8 : nil)
        radius = st.num("radius")
        let pos = spec.dict("position") ?? [:]
        at = CGPoint(json: pos["at"])
        align = pos.str("align")
        tone = spec.str("tone") ?? "neutral"
        // Standard cards show for a few seconds and tuck into the screen edge; widgets and fullscreen stay put.
        let requested = spec.str("dock") ?? (free ? "stay" : "tuck")
        dock = fullscreen ? "stay" : (["tuck", "stay", "discard"].contains(requested) ? requested : "tuck")
        tuckAfter = max(0.5, spec.num("tuck_after") ?? 5)
        let blocks = CardStyle.blockTypes(spec["blocks"])
        focusable = spec.bool("focusable") ?? (spec.bool("chips") == false || !blocks.isDisjoint(with: ["input", "checklist", "canvas"]))
    }

    private static func blockTypes(_ v: Any?) -> Set<String> {
        var out: Set<String> = []
        for b in (v as? [[String: Any]]) ?? [] {
            if let t = b.str("type") { out.insert(t) }
            out.formUnion(blockTypes(b["blocks"]))
        }
        return out
    }

    /// Explicit placement (`position.at` or `position.align` on the anchor's display), nil = orbit/shelf.
    func origin(size: CGSize, anchor: CGRect?) -> CGPoint? {
        let f = Cards.feather
        if let p = at { return CGPoint(x: p.x - f, y: p.y - f) }
        guard let a = align else { return nil }
        let screen = anchor.flatMap { Geo.screen(for: $0) } ?? NSScreen.screens[0]
        let v = Geo.visibleFrame(of: screen)
        let x: CGFloat = a.contains("left") ? v.minX + 24 - f : a.contains("right") ? v.maxX - size.width - 24 + f : v.midX - size.width / 2
        let y: CGFloat = a.contains("top") ? v.minY + 24 - f : a.contains("bottom") ? v.maxY - size.height - 24 + f : v.midY - size.height / 2
        return CGPoint(x: x, y: y)
    }
}

extension Notification.Name {
    static let genieCardHover = Notification.Name("genie.card.hover")
}

/// Mist: Genie's voice made visible, and the borderless input (02 §6, 06 §8).
final class Mist: NSObject, AVSpeechSynthesizerDelegate {
    static let shared = Mist()
    /// Transparent margin around the words: the haze must fade to nothing inside the window, never at its edge.
    static let feather: CGFloat = 132
    private var panelStorage: GlassPanel?
    private let synth = AVSpeechSynthesizer()
    var tts = ProcessInfo.processInfo.environment["GENIE_TTS"] != "0"
    var onSubmit: ((String, String?) -> Void)?
    private var inputQuestion: String?
    var onInputCancel: (() -> Void)?
    var onChoice: ((String, [String: Any]) -> Void)?
    private(set) var chipsId: String?
    private(set) var inputMode = false
    private var speaking = false
    private var utterance: AVSpeechUtterance?
    private var captionVersion = 0
    private var visibilityVersion = 0
    private var fadingOut = false
    private var progressText = ""
    private var retryExpiry: DispatchWorkItem?
    var showingVoiceRetry: Bool { retryExpiry != nil }
    private var operation: String? {
        // During an operation Mist handles each WebKit size report in one place().
        // A parallel GlassPanel resize animation would restore the previous origin.
        didSet { panelStorage?.operationFrame = operation != nil }
    }
    var interactive: Bool { inputMode || chipsId != nil }

    var operationSize: CGSize {
        let size = reportedSize ?? .zero
        return CGSize(width: max(230, size.width - 2 * Mist.feather),
                      height: max(36, min(180, size.height - 2 * Mist.feather)))
    }

    // Reserve one short status line while WebKit is measuring it. A hidden
    // result from the previous task must not determine this task's parking spot.
    var workspaceSize: CGSize {
        guard !progressText.isEmpty || speaking || streaming, let size = reportedSize else {
            return CGSize(width: 230, height: 36)
        }
        return CGSize(width: max(1, size.width - 2 * Self.feather),
                      height: max(1, size.height - 2 * Self.feather))
    }

    func beginOperation(_ group: String) {
        guard group != operation else { return }
        operation = group
        guard !interactive else { return }
        anchorPoint = nil
        cancelRetryExpiry()
        progressText = ""
        cancelCaption()
        panelStorage?.js("GenieUI.mist.beginOperation()")
    }

    func finishOperation(_ group: String?) {
        guard group == nil || group == operation else { return }
        operation = nil
        cancelRetryExpiry()
        progressText = ""
        panelStorage?.call("GenieUI.mist.status", "")
        panelStorage?.js("GenieUI.mist.settle()")
        if !interactive && !speaking && !streaming { hide() }
    }

    private func cancelCaption() {
        captionVersion &+= 1
        streamEndWork?.cancel(); streamEndWork = nil
        streaming = false
        utterance = nil
        if synth.isSpeaking { synth.stopSpeaking(at: .immediate) }
        if speaking { speechEnded() }
    }

    func followOrb() {
        if anchorPoint == nil, panelStorage?.isVisible == true { reposition() }
    }

    private var panel: GlassPanel {
        if let p = panelStorage { return p }
        // Wide transparent margin: the blurred orbs must fade out inside the window, never against its edge.
        let p = GlassPanel(page: "glass.html", feather: Mist.feather, radius: 24, material: .popover, level: .popUpMenu)
        p.operationFrame = operation != nil
        p.backdrop = .none            // the light itself is the backdrop (no frosted ellipse)
        p.ignoresMouseEvents = true   // only chips and the input box take clicks
        let tone = "'\(ProcessInfo.processInfo.environment["OPENGENIE_MIST_TONE"] ?? Prefs.mistTone)'"
        p.js("GenieUI.init('mist', \(Mist.feather), \(tone))")
        p.onMessage = { [weak self] m in self?.handle(m) }
        synth.delegate = self
        panelStorage = p
        return p
    }

    private func handle(_ m: [String: Any]) {
        switch m.str("type") {
        case "submit":
            Stage.shared.userActivity()
            let text = m.str("text") ?? ""
            let question = inputQuestion
            endInput(keepVisible: true)
            onSubmit?(text, question)
        case "cancel":
            Stage.shared.userActivity()
            cancelInput()
        case "draft":
            draftEmpty = m.bool("empty") ?? true
            if draftEmpty { inputOpenedAt = CACurrentMediaTime() }
            if let text = m.str("text") { Prefs.mistDraft = text }
            Stage.shared.userActivity()
        case "gone":
            if !interactive && !speaking && !streaming && progressText.isEmpty { hide() }
        case "interactive":
            panel.ignoresMouseEvents = !(m.bool("on") ?? false) && !inputMode
        case "choice":
            Stage.shared.userActivity()
            let id = m.str("id") ?? chipsId ?? ""
            let action = m.dict("action") ?? [:]
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [weak self] in self?.clearChoices(id: id) }
            onChoice?(id, action)
        case "size":
            if let w = m.num("w"), let h = m.num("h") { reportedSize = CGSize(width: w, height: h) }
            if inputMode || panel.isVisible {
                Stage.shared.recheckOperationSpace()
                reposition()
            }
        default: break
        }
    }

    private var anchorPoint: CGPoint?
    /// The page's last reported size. The window animates toward it; positioning must use this target, not the
    /// mid-animation frame, or a growing row of chips lands off-centre.
    private var reportedSize: CGSize?

    private func reposition() {
        let p = panel
        let size = reportedSize ?? p.frame.size
        let c = anchorPoint ?? Stage.shared.presentationEmberCenter
        guard let screen = Geo.screen(containing: c) else { return }
        let vis = Geo.visibleFrame(of: screen)
        if anchorPoint == nil && !interactive {
            let inner = CGSize(width: max(0, size.width - 2 * p.feather), height: max(0, size.height - 2 * p.feather))
            let rect = OperationLayout.caption(orb: c, size: inner, visible: vis, beside: Stage.shared.captionBesideOrb)
            p.place(topLeft: CGPoint(x: rect.minX - p.feather, y: rect.minY - p.feather), size: size)
            return
        }
        // Where the words start: under the orb (a fixed gap), or right at the anchor. The window adds `feather` around them.
        let contentTop = anchorPoint == nil ? c.y + 96 : c.y
        var x = anchorPoint == nil ? c.x - size.width / 2 : c.x - p.feather
        var y = contentTop - p.feather
        x = min(max(x, vis.minX - p.feather), vis.maxX - size.width + p.feather)
        y = min(max(y, vis.minY - p.feather), vis.maxY - size.height + p.feather)
        p.place(topLeft: CGPoint(x: x, y: y), size: size)
    }

    private func appear() {
        visibilityVersion &+= 1
        let p = panel
        reposition()
        // A new question may arrive in the same run-loop iteration as hide().
        // Its panel still reports alpha=1 until the first fade frame. Override
        // the animation, not just the old orderOut completion.
        if fadingOut || !p.isVisible || p.alphaValue < 1 {
            fadingOut = false
            p.alphaValue = p.isVisible ? p.alphaValue : 0
            p.orderFrontRegardless()
            NSAnimationContext.runAnimationGroup { $0.duration = 0.28; p.animator().alphaValue = 1 }
        }
    }

    func hide() {
        guard let p = panelStorage, p.isVisible else { return }
        fadingOut = true
        visibilityVersion &+= 1
        let version = visibilityVersion
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.35; p.animator().alphaValue = 0 }) { [weak self] in
            guard let self, self.visibilityVersion == version else { return }
            self.fadingOut = false
            if !self.interactive { p.orderOut(nil) }
        }
    }

    /// Speak a line: streamed glyph by glyph, synced to TTS when enabled.
    func say(_ text: String, near: CGPoint? = nil, voice: Bool = true, operation group: String? = nil) {
        guard !text.isEmpty else { return }
        if let group, let operation, operation != group { return }
        cancelCaption()
        let version = captionVersion
        if !inputMode { anchorPoint = near }   // typing: the box stays where it is
        speaking = true
        let spoken = tts && voice   // voice: false = a subtitle only (a connector's quiet notification)
        panel.call("GenieUI.mist.say", ["text": text, "paced": !spoken])
        appear()
        Stage.shared.ember.talk(from: CACurrentMediaTime(), duration: spoken ? Double(text.count) / 6.5 + 0.3 : Double(text.count) / 14 + 0.6)
        SettingsWindow.shared.talk(after: 0, seconds: spoken ? Double(text.count) / 6.5 + 0.3 : Double(text.count) / 14 + 0.6)
        Stage.shared.aura.speaking = true
        if !inputMode { Stage.shared.setMode(.engaged) }
        if spoken {
            let u = AVSpeechUtterance(string: text)
            utterance = u
            u.voice = Mist.bestVoice(for: text)
            u.rate = 0.53
            u.preUtteranceDelay = 0.05
            synth.speak(u)
        } else {
            let dur = Double(text.count) / 14 + 1.5
            DispatchQueue.main.asyncAfter(deadline: .now() + dur) { [weak self] in
                if let self, self.captionVersion == version { self.speechEnded() }
            }
        }
    }

    /// A line of the app's own (update checks, …) in Genie's voice: genie-core has the live voice session say it, so it
    /// sounds like everything else Genie says — the system TTS never stands in for the chosen voice (core falls back
    /// to it only when no voice model is configured). `ask` makes it a question the user can answer out loud: each
    /// option is a chip item plus `words` that count as picking it, tried in order; the pick comes back as `app.answer`
    /// and goes where a click on that chip goes. Without genie-core the line is a subtitle only.
    func speak(_ text: String, ask id: String? = nil, options: [[String: Any]] = []) {
        guard !text.isEmpty else { return }
        guard Bridge.shared.isConnected else { say(text, voice: false); return }
        var d: [String: Any] = ["text": text]
        if let id, !options.isEmpty { d["ask"] = ["id": id, "options": options] }
        Bridge.shared.emit("app.say", d)
    }

    /// The user answered a `speak(…, ask:)` question out loud: the same as clicking that chip.
    func answered(id: String, action: [String: Any]) {
        clearChoices(id: id)
        onChoice?(id, action)
    }

    // MARK: Streaming speech from the duplex model (text arrives per unit, revealed as its audio plays)

    private var streaming = false
    private var streamEndWork: DispatchWorkItem?

    func stream(_ text: String, delay: Double, duration: Double) {
        streamEndWork?.cancel()
        if !streaming {
            cancelCaption()
            streaming = true
            if !inputMode { anchorPoint = nil }
            panel.js("GenieUI.mist.streamStart()")
            appear()
        }
        panel.call("GenieUI.mist.stream", ["text": text, "delay": Int(delay * 1000), "dur": Int(duration * 1000)])
        Stage.shared.ember.talk(from: CACurrentMediaTime() + delay, duration: duration)
        SettingsWindow.shared.talk(after: delay, seconds: duration)
    }

    func streamEnd(after seconds: Double) {
        guard streaming else { return }
        streamEndWork?.cancel()
        let version = captionVersion
        let w = DispatchWorkItem { [weak self] in
            guard let self, self.captionVersion == version else { return }
            self.streaming = false
            self.panel.js("GenieUI.mist.finish()")
        }
        streamEndWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + max(0, seconds), execute: w)
    }

    func stopSpeaking() {
        cancelCaption()
        if !interactive { panelStorage?.js("GenieUI.mist.clear()") }
    }

    private func speechEnded() {
        Stage.shared.ember.quiet()
        speaking = false
        Stage.shared.aura.speaking = false
        if Stage.shared.aura.mode == .engaged { Stage.shared.setMode(.ambient) }
    }

    /// Decision chips under the subtitle near Genie's origin (questions, confirmations, card buttons).
    func choices(id: String, items: [[String: Any]], prompt: String?) {
        if items.isEmpty { clearChoices(id: id); return }
        chipsId = id
        if !inputMode { anchorPoint = nil }   // decisions always appear under the orb, whatever was said before
        var arg: [String: Any] = ["id": id, "items": items]
        if let prompt { arg["prompt"] = prompt }
        panel.call("GenieUI.mist.choices", arg)
        appear()
    }

    func clearChoices(id: String?) {
        guard let current = chipsId, id == nil || id == current else { return }
        chipsId = nil
        panelStorage?.call("GenieUI.mist.clearChoices", ["id": current])
    }

    private func cancelRetryExpiry() {
        retryExpiry?.cancel()
        retryExpiry = nil
    }

    /// A connection warning can occupy an idle status line but never displace a
    /// question, operation, or subsequent progress update. No cross-launch state.
    func voiceRetry(_ text: String?) {
        guard let text, !text.isEmpty else {
            if showingVoiceRetry { status(nil) }
            return
        }
        guard !interactive, !speaking, !streaming, operation == nil,
              progressText.isEmpty || showingVoiceRetry else { return }
        status(text)
        let expiry = DispatchWorkItem { [weak self] in self?.voiceRetry(nil) }
        retryExpiry = expiry
        DispatchQueue.main.asyncAfter(deadline: .now() + 6, execute: expiry)
    }

    func status(_ text: String?) {
        cancelRetryExpiry()
        let message = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        progressText = message
        if message.isEmpty {
            panelStorage?.call("GenieUI.mist.status", "")
            return
        }
        panel.call("GenieUI.mist.status", message)
        appear()
    }

    private var toneIsDark: Bool {
        let t = ProcessInfo.processInfo.environment["OPENGENIE_MIST_TONE"] ?? Prefs.mistTone
        if t == "auto" { return NSApp.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua }
        return t != "light"
    }

    /// Subtitle tone: dark | light | auto. Applies to the next line (and the current one if it is showing).
    func setTone(_ tone: String) {
        guard ["dark", "light", "auto"].contains(tone) else { return }
        panelStorage?.js("GenieUI.mist.setTone('\(tone)')")
        if inputMode { panelStorage?.backdrop = .pane(outset: 30, falloff: 22, radius: 18, dark: toneIsDark) }
    }

    func beginInput(referents: [[String: Any]], near: CGPoint?) {
        voiceRetry(nil)
        inputMode = true
        inputQuestion = chipsId?.hasPrefix("lpq_") == true ? chipsId : nil
        draftEmpty = true
        inputOpenedAt = CACurrentMediaTime()
        Stage.shared.userActivity()
        watchClicks(true)
        anchorPoint = near
        let p = panel
        p.allowKey = true
        p.ignoresMouseEvents = false
        let placeholder = inputQuestion == nil ? "要我做什么？" : "直接回答，或输入「取消任务」"
        p.call("GenieUI.mist.input", ["referents": referents, "placeholder": placeholder, "draft": Prefs.mistDraft])
        // Frosted glass behind the typing pane: solid ~8 pt past the words, fading out over the next 22 pt.
        p.backdrop = .pane(outset: 30, falloff: 22, radius: 18, dark: toneIsDark)
        appear()
        p.makeKeyAndOrderFront(nil)
        p.makeFirstResponder(p.web)
        p.js("GenieUI.mist.focus()")
        Stage.shared.setMode(.attentive)
    }

    /// Close the input without submitting (Esc in the box, or a second click on the orb).
    func cancelInput() {
        guard inputMode else { return }
        endInput(keepVisible: false)
        onInputCancel?()
    }

    func endInput(keepVisible: Bool) {
        guard inputMode else { return }
        inputMode = false
        inputQuestion = nil
        watchClicks(false)
        let p = panel
        p.js("GenieUI.mist.endInput()")
        p.backdrop = .none
        p.allowKey = false
        p.ignoresMouseEvents = chipsId == nil
        p.resignKey()
        if !keepVisible {
            if chipsId == nil { hide() } else { appear() }
            if Stage.shared.aura.mode == .attentive { Stage.shared.setMode(.ambient) }
        }
    }

    // MARK: Clicking away

    /// Nothing typed yet (the page reports it as you type).
    private var draftEmpty = true
    private var inputOpenedAt: CFTimeInterval = 0
    /// An empty input left open for too long lets go on its own (the orb should not stay "attentive" forever).
    var inputIdle: Bool { inputMode && draftEmpty && CACurrentMediaTime() - inputOpenedAt > 120 }
    private var clickMonitors: [Any] = []

    /// While the box is open, a click anywhere else closes it — but only when nothing has been typed; a draft stays
    /// until it is sent, Esc'd, or the orb is clicked again. ⌥-clicks are pointing, and the orb toggles the box itself.
    private func watchClicks(_ on: Bool) {
        clickMonitors.forEach { NSEvent.removeMonitor($0) }
        clickMonitors.removeAll()
        guard on else { return }
        let mask: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        // other apps' windows (and the click-through stage over them)
        if let g = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] e in self?.clickedAway(e) }) {
            clickMonitors.append(g)
        }
        // our own windows: cards, settings, and the empty margin around the box
        if let l = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] e in
            guard let self, let w = e.window else { return e }
            if w === OrbHandle.shared.window { return e }
            if w === self.panelStorage, self.onPane(e.locationInWindow) { return e }
            self.clickedAway(e)
            return e
        }) { clickMonitors.append(l) }
    }

    /// The box itself: the page sits `feather` in from the window edges; its frosted pane reaches 30 pt past that.
    private func onPane(_ p: CGPoint) -> Bool {
        guard let panel = panelStorage, let v = panel.contentView else { return false }
        let inset = max(0, panel.feather - 30)
        return v.bounds.insetBy(dx: inset, dy: inset).contains(p)
    }

    private func clickedAway(_ e: NSEvent) {
        guard inputMode, draftEmpty, !e.modifierFlags.contains(.option) else { return }
        DispatchQueue.main.async { [weak self] in self?.cancelInput() }   // not from inside the monitor callback
    }

    static func bestVoice(for text: String) -> AVSpeechSynthesisVoice? {
        let zh = text.unicodeScalars.contains { $0.value >= 0x4E00 && $0.value <= 0x9FFF }
        let lang = zh ? "zh-CN" : "en-US"
        let voices = AVSpeechSynthesisVoice.speechVoices().filter { $0.language == lang }
        return voices.max { $0.quality.rawValue < $1.quality.rawValue } ?? AVSpeechSynthesisVoice(language: lang)
    }

    // MARK: AVSpeechSynthesizerDelegate

    func speechSynthesizer(_ s: AVSpeechSynthesizer, willSpeakRangeOfSpeechString r: NSRange, utterance: AVSpeechUtterance) {
        let ns = utterance.speechString as NSString
        let upto = ns.substring(to: min(r.location + r.length, ns.length)).count
        onMain { if self.utterance === utterance { self.panel.js("GenieUI.mist.reveal(\(upto))") } }
    }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        onMain {
            guard self.utterance === utterance else { return }
            self.utterance = nil
            self.panel.js("GenieUI.mist.finish()")
            self.speechEnded()
        }
    }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        onMain { if self.utterance === utterance { self.utterance = nil; self.speechEnded() } }
    }
}
