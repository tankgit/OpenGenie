import AppKit

/// Right-click on a card (docs/02 §7): a small native menu of things to do with the card itself, instead of the web
/// view's Reload / Inspect Element. It is WebKit's own context menu with its items replaced (GenieWebView), so it
/// opens like any context menu even while OpenGenie is in the background.
extension Cards {
    /// Fill the card's right-click menu (WebKit's own menu, emptied: GenieWebView.willOpenMenu). The page has just told
    /// us what was under the pointer (`menuctx`: selected text, a link); `hasSelection` is WebKit's own view of it.
    func fillMenu(_ menu: NSMenu, _ cid: String, _ p: GlassPanel, hasSelection: Bool) {
        Stage.shared.userActivity()
        let ctx = menuContext[cid].flatMap { CACurrentMediaTime() - $0.at < 2 ? $0 : nil }
        let selection = hasSelection ? (ctx?.selection ?? "").trimmingCharacters(in: .whitespacesAndNewlines) : ""
        let link = ctx?.link
        let add = { (title: String, symbol: String, enabled: Bool, run: @escaping () -> Void) in
            let it = CardMenuItem(title: title, run: run)
            it.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
            it.isEnabled = enabled
            menu.addItem(it)
        }

        // asking Genie about it: the input opens under the card with the card as what you point at
        add("问 Genie 这张卡片…", "sparkles", true) { [weak self] in self?.askAbout(cid, selection: selection) }
        menu.addItem(.separator())

        if !selection.isEmpty {
            add("拷贝选中的文字", "doc.on.doc", true) { Cards.copy(selection) }
        }
        add("拷贝卡片内容", "doc.on.clipboard", true) { [weak p] in
            p?.web.evaluateJavaScript("GenieUI.cardText()") { v, _ in
                if let t = v as? String, !t.isEmpty { Cards.copy(t); Mist.shared.status("已拷贝"); Cards.clearStatus() }
            }
        }
        if let link, !link.isEmpty {
            add("打开链接", "arrow.up.forward.square", true) {
                if let u = URL(string: link), u.scheme != nil { NSWorkspace.shared.open(u) }
                else { NSWorkspace.shared.open(URL(fileURLWithPath: (link as NSString).expandingTildeInPath)) }
            }
        }
        add("存到信息库", "tray.and.arrow.down", CoreLink.shared.connected) { [weak p] in
            p?.web.evaluateJavaScript("GenieUI.cardText()") { v, _ in
                guard let t = v as? String, !t.isEmpty else { return }
                let title = (self.titles[cid] ?? "").isEmpty ? "卡片" : self.titles[cid]!
                CoreLink.shared.call("library.add", ["text": t, "title": title, "tags": ["卡片"]]) { r in
                    if case .success = r { Stage.shared.ember.play(.nod); Mist.shared.status("已存到信息库"); Cards.clearStatus() }
                    else { Mist.shared.status("没存进去"); Cards.clearStatus() }
                }
            }
        }
        add("截图到剪贴板", "camera.viewfinder", Capture.permitted) { [weak self] in self?.snapshot(cid) }
        let saved = SavedCards.shared.isSaved(cid)
        add(saved ? "更新保存的卡片" : "保存卡片", saved ? "bookmark.fill" : "bookmark", !(styles[cid]?.fullscreen ?? false)) { [weak p] in
            p?.js("GenieUI.requestSave && GenieUI.requestSave()")
        }
        menu.addItem(.separator())

        // collections (docs/02 §7.9): an entry of a collection pops out; a card goes into a collection
        if isCollection(cid) {
            if let f = ctx?.fold, (f["detach"] as? Bool) == true, let fid = f["id"] as? String {
                let t = (f["title"] as? String ?? "").prefix(18)
                add(t.isEmpty ? "单独显示这一条" : "单独显示「\(t)」", "arrow.up.forward.square", true) { [weak p] in
                    let arg = (try? JSONSerialization.data(withJSONObject: [fid])).flatMap { String(data: $0, encoding: .utf8) } ?? "[]"
                    p?.js("GenieUI.detachFold(...\(arg))")
                }
            }
            if cid.hasPrefix("col.") {
                add("全部拆开", "square.stack.3d.down.right", true) { [weak self] in self?.detachAll(cid) }
            }
            menu.addItem(.separator())
        } else if collectable(cid) {
            let sub = NSMenu()
            if origins[cid] == "notices" {   // only a card that came out of the notices card can go back into it
                let it = CardMenuItem(title: "通知", run: { [weak self] in self?.collect(cid, into: "notices") })
                it.image = NSImage(systemSymbolName: "envelope", accessibilityDescription: nil)
                sub.addItem(it)
            }
            for c in collectionList {
                let it = CardMenuItem(title: "\(c.name)（\(c.order.count)）", run: { [weak self] in self?.collect(cid, into: c.id) })
                it.image = NSImage(systemSymbolName: "square.stack", accessibilityDescription: nil)
                sub.addItem(it)
            }
            if sub.numberOfItems > 0 { sub.addItem(.separator()) }
            let new = CardMenuItem(title: "新建集合…", run: { [weak self] in self?.collect(cid, into: "new") })
            new.image = NSImage(systemSymbolName: "plus.rectangle.on.rectangle", accessibilityDescription: nil)
            sub.addItem(new)
            let holder = NSMenuItem(title: "收进卡片集合", action: nil, keyEquivalent: "")
            holder.image = NSImage(systemSymbolName: "square.stack.3d.up", accessibilityDescription: nil)
            holder.submenu = sub
            menu.addItem(holder)
            menu.addItem(.separator())
        }

        // where it sits
        let docked = docks[cid] != nil
        let pinned = styles[cid]?.dock == "stay"
        add(pinned ? "取消固定" : "固定在屏幕上", pinned ? "pin.slash" : "pin", true) { [weak self] in self?.setPinned(cid, !pinned) }
        if !(styles[cid]?.fullscreen ?? false) {   // any card can be folded to the edge by hand
            add(docked ? "收到屏幕边上" : "收进屏幕边", "sidebar.right", true) { [weak self] in self?.tuckNow(cid) }
        }
        add("移到屏幕中间", "rectangle.center.inset.filled", true) { [weak self] in self?.center(cid) }
        menu.addItem(.separator())

        add("关闭", "xmark", true) { [weak self] in self?.close(cid, mode: "dissolve"); self?.onClosed?(cid) }
        let others = ids.filter { $0 != cid && (frame(of: $0) != nil) }
        if !others.isEmpty {
            add("关闭其他卡片（\(others.count)）", "xmark.square", true) { [weak self] in self?.closeAll(except: [cid]) }
        }

        // keep the card out while its menu is open
        if var d = docks[cid] { d.outsideSince = nil; d.notBefore = max(d.notBefore, CACurrentMediaTime() + 3); docks[cid] = d }
    }

    private static func copy(_ s: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(s, forType: .string)
    }

    private static var statusWork: DispatchWorkItem?
    private static func clearStatus() {
        statusWork?.cancel()
        let w = DispatchWorkItem { Mist.shared.status(nil) }
        statusWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4, execute: w)
    }

    /// "问 Genie": the input opens below the card, with the card (and any selected text) as what the user means.
    private func askAbout(_ cid: String, selection: String) {
        guard let r = frame(of: cid) else { return }
        var label = (titles[cid] ?? "").isEmpty ? "这张卡片" : "卡片「\(titles[cid]!)」"
        if !selection.isEmpty { label += "里选中的：\(selection.prefix(60))" }
        let ref = Referent(target: .card(cid), rect: r, kind: "card", label: label, info: selection.isEmpty ? [:] : ["selection": selection])
        Pointing.shared.lock([ref])
        Mist.shared.beginInput(referents: [["label": label, "kind": "card"]], near: CGPoint(x: r.minX, y: r.maxY + 10))
    }

    private func snapshot(_ cid: String) {
        guard let r = frame(of: cid) else { return }
        Task.detached {
            do {
                let shot = try await Capture.region(r.insetBy(dx: -2, dy: -2), maxDim: 2400, quality: 0.92, includeSelf: true)
                await MainActor.run {
                    guard let img = NSImage(data: shot.jpeg) else { return }
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.writeObjects([img])
                    Stage.shared.ember.play(.nod)
                    Mist.shared.status("截图已拷贝")
                    Cards.clearStatus()
                }
            } catch {
                await MainActor.run { Mist.shared.status("截不了图"); Cards.clearStatus() }
            }
        }
    }
}

/// A menu item that runs a closure.
final class CardMenuItem: NSMenuItem {
    private let run: () -> Void
    init(title: String, run: @escaping () -> Void) {
        self.run = run
        super.init(title: title, action: #selector(fire), keyEquivalent: "")
        target = self
    }
    required init(coder: NSCoder) { fatalError("not used") }
    @objc private func fire() { run() }
}
