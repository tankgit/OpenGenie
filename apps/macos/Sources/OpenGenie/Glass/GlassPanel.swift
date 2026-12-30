import AppKit
import WebKit

/// Soft-edged mask for NSVisualEffectView: no hard border, the blur fades out over `feather` points (02 §6.1, §7.1).
enum FeatherMask {
    private static var cache: [String: NSImage] = [:]

    static func image(radius: CGFloat, feather: CGFloat) -> NSImage {
        let key = "\(radius)-\(feather)"
        if let c = cache[key] { return c }
        let edge = radius + feather
        let sizePt = 2 * edge + 2
        let scale: CGFloat = 2
        let px = Int(sizePt * scale)
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                                   samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                   bytesPerRow: px * 4, bitsPerPixel: 32)!
        let data = rep.bitmapData!
        let inner = CGRect(x: feather, y: feather, width: sizePt - 2 * feather, height: sizePt - 2 * feather)
        let half = CGSize(width: inner.width / 2, height: inner.height / 2)
        let c = CGPoint(x: inner.midX, y: inner.midY)
        let r = max(radius, 0.01)
        for y in 0..<px {
            for x in 0..<px {
                let p = CGPoint(x: (CGFloat(x) + 0.5) / scale, y: (CGFloat(y) + 0.5) / scale)
                let qx = abs(p.x - c.x) - half.width + r, qy = abs(p.y - c.y) - half.height + r
                let outside = hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r
                var a: CGFloat
                if outside <= 0 { a = 1 } else {
                    let t = min(outside / max(feather, 0.01), 1)
                    a = pow(1 - t, 2.2)   // soft, gaussian-like falloff
                }
                let o = (y * px + x) * 4
                let v = UInt8(max(0, min(255, a * 255)))
                data[o] = v; data[o + 1] = v; data[o + 2] = v; data[o + 3] = v
            }
        }
        let img = NSImage(size: NSSize(width: sizePt, height: sizePt))
        img.addRepresentation(rep)
        img.capInsets = NSEdgeInsets(top: edge, left: edge, bottom: edge, right: edge)
        img.resizingMode = .stretch
        cache[key] = img
        return img
    }
}

extension FeatherMask {
    /// Radial, elliptical falloff stretched to the panel: a glow with no edges at all (mist backdrop).
    static let ellipse: NSImage = {
        let px = 128
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8, samplesPerPixel: 4,
                                   hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: px * 4, bitsPerPixel: 32)!
        let d = rep.bitmapData!
        for y in 0..<px {
            for x in 0..<px {
                let nx = (Double(x) + 0.5) / Double(px) * 2 - 1, ny = (Double(y) + 0.5) / Double(px) * 2 - 1
                let r = (nx * nx + ny * ny).squareRoot()
                let a = r < 0.35 ? 1 : max(0, 1 - (r - 0.35) / 0.65)
                let v = UInt8(pow(a, 1.8) * 255)
                let o = (y * px + x) * 4
                d[o] = v; d[o + 1] = v; d[o + 2] = v; d[o + 3] = v
            }
        }
        let img = NSImage(size: NSSize(width: px, height: px))
        img.addRepresentation(rep)
        img.resizingMode = .stretch
        return img
    }()
}

/// Clicks reach the page on the first press, even though our panels never become key.
final class GenieWebView: WKWebView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    /// The web view's own menu (Reload, Inspect Element…) never shows. A card fills it with its own items
    /// (GlassPanel.contextMenu → CardMenu); a text field being typed into keeps Cut / Copy / Paste; anything else gets
    /// an empty menu, which doesn't appear. Filling WebKit's menu (rather than popping up another one later) is what
    /// makes it show while OpenGenie isn't the frontmost app.
    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        let ids = Set(menu.items.compactMap { $0.identifier?.rawValue })
        let editable = ids.contains("WKMenuItemIdentifierPaste") || ids.contains("WKMenuItemIdentifierCut")
        if !editable, let p = window as? GlassPanel, let fill = p.contextMenu {
            let hasSelection = ids.contains("WKMenuItemIdentifierCopy")
            menu.removeAllItems()
            menu.autoenablesItems = false
            fill(menu, hasSelection)
        } else {
            let keep: Set<String> = ["WKMenuItemIdentifierCut", "WKMenuItemIdentifierCopy", "WKMenuItemIdentifierPaste",
                                     "WKMenuItemIdentifierSelectAll"]
            menu.items.removeAll { !keep.contains($0.identifier?.rawValue ?? "") }
            while menu.items.first?.isSeparatorItem == true { menu.removeItem(at: 0) }
            while menu.items.last?.isSeparatorItem == true { menu.removeItem(at: menu.items.count - 1) }
        }
        super.willOpenMenu(menu, with: event)
    }
    /// An interactive card takes the keyboard when it is clicked (GlassPanel.takesFocusOnClick): the panel becomes key,
    /// the page gets the click and the focus, and typing, arrows, Tab and shortcuts reach it.
    override func mouseDown(with event: NSEvent) {
        if let p = window as? GlassPanel, p.takesFocusOnClick, !p.isKeyWindow { p.focusForTyping() }
        super.mouseDown(with: event)
    }
}

private final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: GlassPanel?
    init(_ t: GlassPanel) { target = t }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        target?.received(m.body)
    }
}

/// Borderless, non-activating glass panel hosting a transparent web view (used by cards and mist).
final class GlassPanel: NSPanel, WKNavigationDelegate {
    /// pane: real backdrop blur behind the page's content box only (the page sits `feather` in from the window edges),
    /// reaching `outset` beyond it and fading out over the last `falloff` points.
    enum Backdrop { case glass, soft, none, pane(outset: CGFloat, falloff: CGFloat, radius: CGFloat, dark: Bool) }
    let effect = NSVisualEffectView()
    let web: WKWebView
    private let cornerRadius: CGFloat
    let feather: CGFloat
    var allowKey = false
    /// Interactive cards: a click makes this panel the key window so the page can take keyboard input.
    var takesFocusOnClick = false
    /// Called when this panel stops being the key window (the user clicked elsewhere).
    var onResignKey: (() -> Void)?
    /// Cards: fill the right-click menu (WebKit's own, emptied first). Bool = the page has selected text.
    var contextMenu: ((NSMenu, Bool) -> Void)?
    var onMessage: (([String: Any]) -> Void)?
    private var loaded = false
    private var pending: [String] = []
    /// Anchor of the panel in global CG coordinates (top-left), kept when content resizes.
    var topLeft: CGPoint = .zero
    /// WebKit reports the full window size, including the feather. The frame can still be in flight.
    private var measuredSize: CGSize?
    var targetSize: CGSize { measuredSize ?? frame.size }
    /// Full-screen canvases keep their frame regardless of the page's reported size.
    var fixedSize = false
    /// Mist fits the *text*, not its 132pt transparent border, to the display.
    /// AppKit must not push that invisible margin below the menu bar.
    var operationFrame = false

    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect {
        operationFrame ? frameRect : super.constrainFrameRect(frameRect, to: screen)
    }

    override var canBecomeKey: Bool { allowKey || takesFocusOnClick }

    /// Take the keyboard without bringing OpenGenie's other windows forward: the app is activated only as far as needed
    /// for key events to arrive (a non-activating panel that is key still gets them).
    func focusForTyping() {
        makeKeyAndOrderFront(nil)
        makeFirstResponder(web)
        js("GenieUI.focused && GenieUI.focused()")
    }

    override func resignKey() {
        super.resignKey()
        onResignKey?()
    }

    /// ⌘C / ⌘V / ⌘X / ⌘A / ⌘Z in a card: there is no Edit menu while the app is an accessory, so route them here.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard takesFocusOnClick, isKeyWindow, event.modifierFlags.intersection(.deviceIndependentFlagsMask).contains(.command) else {
            return super.performKeyEquivalent(with: event)
        }
        let shift = event.modifierFlags.contains(.shift)
        let action: Selector?
        switch event.charactersIgnoringModifiers?.lowercased() {
        case "c": action = #selector(NSText.copy(_:))
        case "v": action = #selector(NSText.paste(_:))
        case "x": action = #selector(NSText.cut(_:))
        case "a": action = #selector(NSText.selectAll(_:))
        case "z": action = shift ? Selector(("redo:")) : Selector(("undo:"))
        default: action = nil
        }
        if let action, NSApp.sendAction(action, to: nil, from: self) { return true }
        return super.performKeyEquivalent(with: event)
    }
    override var canBecomeMain: Bool { false }

    init(page: String, feather: CGFloat, radius: CGFloat, material: NSVisualEffectView.Material = .popover,
         level: NSWindow.Level = .statusBar) {
        self.feather = feather
        let cfg = WKWebViewConfiguration()
        let ucc = WKUserContentController()
        cfg.userContentController = ucc
        cfg.preferences.setValue(ProcessInfo.processInfo.environment["GENIE_WEB_INSPECTOR"] == "1", forKey: "developerExtrasEnabled")
        // A card folded into the screen edge is a hidden window: WebKit would throttle its timers to one every ~2.5 s
        // (measured) and stop animation frames. Live cards keep polling while folded (docs/02 §7.11).
        cfg.preferences.inactiveSchedulingPolicy = .none
        web = GenieWebView(frame: .zero, configuration: cfg)
        cornerRadius = radius
        super.init(contentRect: NSRect(x: 0, y: 0, width: 300, height: 120),
                   styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        ucc.add(WeakHandler(self), name: "genie")
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        self.level = level
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        isFloatingPanel = true
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        isReleasedWhenClosed = false
        isMovableByWindowBackground = false

        let root = NSView(frame: NSRect(x: 0, y: 0, width: 300, height: 120))
        root.wantsLayer = true
        effect.frame = root.bounds
        effect.autoresizingMask = [.width, .height]
        effect.material = material
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.maskImage = FeatherMask.image(radius: radius, feather: feather)
        root.addSubview(effect)
        web.frame = root.bounds
        web.autoresizingMask = [.width, .height]
        web.setValue(false, forKey: "drawsBackground")
        web.underPageBackgroundColor = .clear
        web.navigationDelegate = self
        root.addSubview(web)
        contentView = root

        let dir = Resources.webDir
        web.loadFileURL(dir.appendingPathComponent(page), allowingReadAccessTo: dir)
        GlassPanel.live.add(self)
        js("window.GenieUI && GenieUI.setTheme && GenieUI.setTheme(\(Theme.cssJSON))")   // queued until the page loads
    }

    /// Every page alive (cards, the mist): a colour theme switch reaches all of them.
    private static let live = NSHashTable<GlassPanel>.weakObjects()
    static func broadcastTheme() {
        let js = "window.GenieUI && GenieUI.setTheme && GenieUI.setTheme(\(Theme.cssJSON))"
        for p in live.allObjects { p.js(js) }
    }

    /// glass: frosted panel with feathered edges (cards) · soft: faint elliptical haze (mist) · none: fully transparent.
    var backdrop: Backdrop = .glass {
        didSet {
            let full = contentView?.bounds ?? effect.frame
            switch backdrop {
            case .glass:
                effect.frame = full; effect.appearance = nil
                effect.isHidden = false; effect.alphaValue = 1
                effect.maskImage = FeatherMask.image(radius: cornerRadius, feather: feather)
            case .soft:
                effect.frame = full; effect.appearance = nil
                effect.isHidden = false; effect.alphaValue = 0.45
                effect.maskImage = FeatherMask.ellipse
            case .none:   // fade out (the typing pane dissolving after a send), then drop it
                guard !effect.isHidden else { break }
                guard isVisible && alphaValue > 0 else { effect.isHidden = true; break }   // not on screen yet: just drop it
                NSAnimationContext.runAnimationGroup({ $0.duration = 0.3; self.effect.animator().alphaValue = 0 }) { [weak self] in
                    guard let self, case .none = self.backdrop else { return }
                    self.effect.isHidden = true
                }
            case .pane(let outset, let falloff, let radius, let dark):
                let inset = max(0, feather - outset)
                effect.frame = full.insetBy(dx: inset, dy: inset)
                effect.material = dark ? .hudWindow : .popover
                effect.appearance = NSAppearance(named: dark ? .vibrantDark : .vibrantLight)
                effect.maskImage = FeatherMask.image(radius: radius, feather: falloff)
                if effect.isHidden { effect.alphaValue = 0; effect.isHidden = false }
                NSAnimationContext.runAnimationGroup { $0.duration = 0.25; self.effect.animator().alphaValue = 1 }
            }
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loaded = true
        let q = pending; pending.removeAll()
        for js in q { web.evaluateJavaScript(js) }
    }

    func js(_ code: String) {
        if loaded { web.evaluateJavaScript(code) { _, err in if let err { Log.warn("js error: \(err)") } } }
        else { pending.append(code) }
    }

    func call(_ fn: String, _ arg: Any) {
        guard JSONSerialization.isValidJSONObject(["a": arg]),
              let d = try? JSONSerialization.data(withJSONObject: ["a": arg]),
              let s = String(data: d, encoding: .utf8) else { Log.warn("bad js arg for \(fn)"); return }
        js("\(fn)((\(s)).a)")
    }

    fileprivate func received(_ body: Any) {
        guard let d = body as? [String: Any] else { return }
        if d.str("type") == "size", let w = d.num("w"), let h = d.num("h"), !fixedSize, !operationFrame {
            resize(to: CGSize(width: w, height: h), animated: !(d.bool("live") ?? false))   // live: the user is sizing it
        }
        onMessage?(d)
    }

    func place(topLeft p: CGPoint, size: CGSize? = nil) {
        topLeft = p
        let target = Geo.toAppKit(CGRect(origin: p, size: size ?? targetSize))
        applyFrame(target, animated: false)
    }

    var cgFrame: CGRect { Geo.toCG(frame) }

    private func resize(to s: CGSize, animated: Bool = true) {
        let size = CGSize(width: ceil(s.width), height: ceil(s.height))
        guard size != measuredSize || size != frame.size else { return }
        measuredSize = size
        if let fit = keepOnScreen {
            // While sliding into the stack, remember new measurements without reversing the slide.
            guard let origin = fit(topLeft, size, !animated) else { return }
            topLeft = origin
        }
        let target = Geo.toAppKit(CGRect(origin: topLeft, size: size))
        applyFrame(target, animated: animated && isVisible && alphaValue > 0.5)
    }

    /// A plain setFrame doesn't cancel AppKit's animator. Even an immediate resize must replace
    /// the old destination, or the edge slide can finish by clipping the newly measured page.
    private func applyFrame(_ target: NSRect, animated: Bool) {
        if !animated && keepOnScreen == nil { setFrame(target, display: true); return }  // Mist / fullscreen
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = animated ? 0.22 : 0
            ctx.timingFunction = CAMediaTimingFunction(controlPoints: 0.16, 1, 0.3, 1)
            self.animator().setFrame(target, display: true)
        }
    }
    /// (origin, measured size, manual resize) → on-screen origin, or nil to defer until tucked.
    var keepOnScreen: ((CGPoint, CGSize, Bool) -> CGPoint?)?
}

/// Small soft label next to a frame ("Safari · Apple 官网").
final class Tags {
    static let shared = Tags()
    private var panels: [String: NSPanel] = [:]

    func show(_ key: String, text: String, at p: CGPoint, tint: SIMD4<Float> = Hue.ion) {
        let panel = panels[key] ?? make()
        panels[key] = panel
        guard let field = panel.contentView?.subviews.compactMap({ $0 as? NSTextField }).first else { return }
        field.stringValue = text.count > 48 ? String(text.prefix(46)) + "…" : text
        field.sizeToFit()
        let pad: CGFloat = 14
        let size = CGSize(width: field.frame.width + pad * 2 + 4, height: 22 + pad)
        field.frame.origin = CGPoint(x: pad + 2, y: (size.height - field.frame.height) / 2)
        let dot = panel.contentView?.subviews.first { $0.identifier?.rawValue == "dot" }
        dot?.frame = NSRect(x: pad - 5, y: size.height / 2 - 2, width: 4, height: 4)
        dot?.layer?.backgroundColor = NSColor(red: CGFloat(tint.x), green: CGFloat(tint.y), blue: CGFloat(tint.z), alpha: 1).cgColor
        let origin = CGPoint(x: p.x - pad + 2, y: p.y - pad / 2)
        panel.setFrame(Geo.toAppKit(CGRect(origin: origin, size: size)), display: true)
        if !panel.isVisible {
            panel.alphaValue = 0
            panel.orderFrontRegardless()
        }
        NSAnimationContext.runAnimationGroup { $0.duration = 0.25; panel.animator().alphaValue = 1 }
    }

    func hide(_ key: String) {
        guard let p = panels.removeValue(forKey: key) else { return }
        NSAnimationContext.runAnimationGroup({ $0.duration = 0.2; p.animator().alphaValue = 0 }) { p.orderOut(nil) }
    }
    func hideAll() { for k in Array(panels.keys) { hide(k) } }

    private func make() -> NSPanel {
        let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 120, height: 34), styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        p.isOpaque = false; p.backgroundColor = .clear; p.hasShadow = false
        p.level = .popUpMenu; p.ignoresMouseEvents = true
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        let root = NSView(frame: p.contentRect(forFrameRect: p.frame)); root.wantsLayer = true
        let fx = NSVisualEffectView(frame: root.bounds)
        fx.autoresizingMask = [.width, .height]
        fx.material = .popover; fx.blendingMode = .behindWindow; fx.state = .active
        fx.maskImage = FeatherMask.image(radius: 9, feather: 7)
        root.addSubview(fx)
        let dot = NSView(frame: .zero); dot.wantsLayer = true; dot.layer?.cornerRadius = 0.5
        dot.identifier = NSUserInterfaceItemIdentifier("dot")
        root.addSubview(dot)
        let f = NSTextField(labelWithString: "")
        f.font = NSFont.systemFont(ofSize: 12, weight: .medium)
        f.textColor = NSColor.labelColor.withAlphaComponent(0.86)
        root.addSubview(f)
        p.contentView = root
        return p
    }
}
