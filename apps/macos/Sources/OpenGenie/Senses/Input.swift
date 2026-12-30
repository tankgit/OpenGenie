import AppKit
import Carbon

/// Global input watching: preemption (06 §3.1), Esc, and the ⌥ gestures (06 §8).
final class InputWatch {
    static let shared = InputWatch()
    var onEsc: (() -> Void)?
    var onOptionHold: ((Bool) -> Void)?
    var onOptionDoubleTap: (() -> Void)?
    var onShiftDuringHold: (() -> Void)?
    /// While ⌥ is held for pointing: a click (where) or Space means "ask about this". The click/space never reaches the app.
    var onAskDuringHold: ((CGPoint?) -> Void)?

    private var monitors: [Any] = []
    private var moveAccum: CGFloat = 0
    private var moveWindowStart: CFTimeInterval = 0

    private var optionDown = false
    private var optionDownAt: CFTimeInterval = 0
    private var optionUsed = false
    private var holdActive = false
    private var lastTapAt: CFTimeInterval = 0
    private var holdTimer: Timer?
    private var shiftWasDown = false

    func start() {
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDown, .rightMouseDown, .otherMouseDown,
                                           .leftMouseDragged, .rightMouseDragged, .scrollWheel, .keyDown, .flagsChanged]
        if let g = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] e in self?.handle(e) }) { monitors.append(g) }
        if let l = NSEvent.addLocalMonitorForEvents(matching: [.flagsChanged, .keyDown], handler: { [weak self] e in
            // typing into a card that has the keyboard is the card's business: no Esc-cancels-the-task, no "the user
            // took over" — the card gets every key (its own Esc hands the keyboard back)
            if e.type == .keyDown, let w = e.window as? GlassPanel, w.takesFocusOnClick, w.isKeyWindow { return e }
            self?.handle(e); return e
        }) { monitors.append(l) }
    }

    private func physical() {
        Hands.shared.notePhysicalInput()
        if Hands.shared.busy { Hands.shared.interrupt(.user) }
    }

    private func handle(_ e: NSEvent) {
        if Synth.isSynthetic(e.cgEvent) { return }
        switch e.type {
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged:
            let now = CACurrentMediaTime()
            if now - moveWindowStart > 0.15 { moveWindowStart = now; moveAccum = 0 }
            moveAccum += hypot(e.deltaX, e.deltaY)
            if moveAccum > 6 { Hands.shared.noteUserMouse(); physical() }
        case .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel:
            if optionDown { optionUsed = true }
            Hands.shared.noteUserMouse()
            physical()
        case .keyDown:
            if optionDown { optionUsed = true }
            if e.keyCode == 53 { onEsc?() } else { physical() }
        case .flagsChanged:
            flags(e.modifierFlags.intersection(.deviceIndependentFlagsMask))
        default: break
        }
    }

    private func flags(_ f: NSEvent.ModifierFlags) {
        let now = CACurrentMediaTime()
        let opt = f.contains(.option)
        let others = !f.intersection([.command, .control]).isEmpty
        let shift = f.contains(.shift)
        if holdActive && shift && !shiftWasDown { onShiftDuringHold?() }
        shiftWasDown = shift

        if opt && !optionDown {
            optionDown = true
            optionDownAt = now
            optionUsed = others
            holdTimer?.invalidate()
            holdTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: false) { [weak self] _ in
                guard let self, self.optionDown, !self.optionUsed else { return }
                self.holdActive = true
                self.arm(true)
                self.onOptionHold?(true)
                if self.shiftWasDown { self.onShiftDuringHold?() }
            }
        } else if !opt && optionDown {
            optionDown = false
            holdTimer?.invalidate()
            if holdActive {
                holdActive = false
                arm(false)
                onOptionHold?(false)
            } else if !optionUsed && !others && now - optionDownAt < 0.25 {
                if now - lastTapAt < 0.42 { lastTapAt = 0; onOptionDoubleTap?() } else { lastTapAt = now }
            }
        } else if optionDown && others {
            optionUsed = true
        }
    }
}

extension InputWatch {
    /// Pointing owns ⌥Space and ⌥-click only while the hold is active (the frame is showing); quick ⌥ shortcuts in
    /// other apps never see a difference.
    fileprivate func arm(_ on: Bool) {
        Hotkey.setAskKey(on)
        ClickTap.shared.armed = on
    }

    /// The hold turned into a question: stop pointing, and let the eventual ⌥ release do nothing.
    func consumeHold() {
        guard holdActive else { return }
        holdActive = false
        optionUsed = true
        arm(false)
    }

    func ask(at p: CGPoint?) {
        guard holdActive else { return }
        onAskDuringHold?(p)
    }
}

/// ⌃⌥Space as a permission-free way to summon input; ⌥Space only while pointing (registered on demand).
enum Hotkey {
    static var handler: (() -> Void)?
    private static var ref: EventHotKeyRef?
    private static var askRef: EventHotKeyRef?
    private static let signature = OSType(0x47454E49)   // 'GENI'

    static func register() {
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
            var hk = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &hk)
            let id = hk.id
            DispatchQueue.main.async { if id == 2 { InputWatch.shared.ask(at: nil) } else { Hotkey.handler?() } }
            return noErr
        }, 1, &spec, nil, nil)
        RegisterEventHotKey(UInt32(kVK_Space), UInt32(controlKey | optionKey), EventHotKeyID(signature: signature, id: 1),
                            GetApplicationEventTarget(), 0, &ref)
    }

    static func setAskKey(_ on: Bool) {
        if on, askRef == nil {
            RegisterEventHotKey(UInt32(kVK_Space), UInt32(optionKey), EventHotKeyID(signature: signature, id: 2),
                                GetApplicationEventTarget(), 0, &askRef)
        } else if !on, let r = askRef {
            UnregisterEventHotKey(r)
            askRef = nil
        }
    }
}

/// ⌥-click while pointing: an active event tap that is only enabled during the hold, swallowing that one click
/// (down and up) so the app under the pointer never gets it. Needs Accessibility, which pointing needs anyway.
final class ClickTap {
    static let shared = ClickTap()
    private var tap: CFMachPort?
    private var swallowUp = false

    var armed = false {
        didSet {
            guard armed != oldValue else { return }
            if armed && tap == nil { install() }
            update()
        }
    }
    /// Stay enabled until the swallowed click's mouse-up has been eaten too, even if the hold ended in between.
    private func update() { if let t = tap { CGEvent.tapEnable(tap: t, enable: armed || swallowUp) } }

    private func install() {
        let mask = CGEventMask(1 << CGEventType.leftMouseDown.rawValue) | CGEventMask(1 << CGEventType.leftMouseUp.rawValue)
        guard let t = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .defaultTap,
                                        eventsOfInterest: mask, callback: { _, type, event, _ in
            ClickTap.shared.handle(type, event)
        }, userInfo: nil) else {
            Log.warn("⌥-click tap unavailable (accessibility not granted?) — ⌥Space still works")
            return
        }
        let src = CFMachPortCreateRunLoopSource(nil, t, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        tap = t
    }

    private func handle(_ type: CGEventType, _ event: CGEvent) -> Unmanaged<CGEvent>? {
        switch type {
        case .tapDisabledByTimeout, .tapDisabledByUserInput:
            if armed, let t = tap { CGEvent.tapEnable(tap: t, enable: true) }
        case .leftMouseDown where armed && event.flags.contains(.maskAlternate) && !Synth.isSynthetic(event):
            swallowUp = true
            let p = event.location
            DispatchQueue.main.async { InputWatch.shared.ask(at: p) }
            return nil
        case .leftMouseUp where swallowUp:
            swallowUp = false
            DispatchQueue.main.async { ClickTap.shared.update() }
            return nil
        default: break
        }
        return Unmanaged.passUnretained(event)
    }
}

private extension Target {
    func sameObject(as other: Target) -> Bool {
        switch (self, other) {
        case let (.window(a), .window(b)): return a == b
        case let (.element(a), .element(b)), let (.card(a), .card(b)): return a == b
        default: return false
        }
    }
}

/// What the user is pointing at (06 §2, §8).
struct Referent {
    var target: Target
    var rect: CGRect
    var kind: String       // "element" | "window"
    var label: String
    var info: [String: Any]

    var json: [String: Any] {
        ["target": target.json, "rect": rect.jsonArray, "kind": kind, "label": label, "info": info]
    }

    /// Only the object the user framed. Never sample the focused control or copy a whole editor.
    var voiceJSON: [String: Any] {
        let secure = info.str("subrole") == "AXSecureTextField"
        let role = info.str("role") ?? ""
        let win = kind == "window" ? info : info.dict("window") ?? [:]
        var detail: [String: Any] = ["role": role]
        if let app = win.str("app") { detail["app"] = String(app.prefix(80)) }
        if let id = win.int("win") { detail["win"] = id }
        if !secure {
            if let title = win.str("title") { detail["title"] = String(title.prefix(120)) }
            if let selection = info.str("selection"), !selection.isEmpty {
                detail["selection"] = String(selection.prefix(600))
            } else if ["AXStaticText", "AXHeading", "AXLink", "AXCell", "AXRow"].contains(role),
                      let value = info.str("value") {
                detail["value"] = String(value.prefix(300))
            }
        }
        return ["target": target.json, "rect": rect.jsonArray, "kind": kind,
                "label": secure ? "安全输入框" : String(label.prefix(120)), "info": detail]
    }
}

/// Reflex layer for pointing: hold ⌥ to see what Genie thinks you point at, ⇧ to add, double-tap ⌥ to talk.
final class Pointing {
    static let shared = Pointing()
    private let resolve: (CGPoint) -> Referent?
    private let queue = DispatchQueue(label: "genie.pointing")
    private var timer: Timer?
    private var lastProbe = CGPoint(x: -1, y: -1)
    private var probing = false
    private(set) var current: Referent?
    private(set) var picked: [Referent] = []
    private(set) var locked: [Referent] = []
    private(set) var lockedAt: CFTimeInterval = 0
    private var released: Referent?
    private var releasedAt: CFTimeInterval = 0
    private(set) var cancelRevision = 0
    /// The first few holds teach the follow-up: click or Space to ask about what is framed.
    private var hint = false

    init(resolve: @escaping (CGPoint) -> Referent? = Pointing.hitTest) {
        self.resolve = resolve
    }

    func hold(_ on: Bool) {
        timer?.invalidate(); timer = nil
        if on {
            released = nil
            if !Mist.shared.inputMode && !locked.isEmpty { clearLocked() }
            Stage.shared.userActivity()
            let shown = UserDefaults.standard.integer(forKey: "pointingHints")
            hint = shown < 8
            if hint { UserDefaults.standard.set(shown + 1, forKey: "pointingHints") }
            Stage.shared.setMode(.attentive)
            lastProbe = CGPoint(x: -1, y: -1)
            timer = Timer.scheduledTimer(withTimeInterval: 1.0 / 20, repeats: true) { [weak self] _ in self?.probe() }
            probe()
        } else {
            Stage.shared.clear("hover")
            // A mic packet may arrive just after ⌥ goes up. Keep the last frame briefly.
            released = picked.isEmpty ? current : nil
            releasedAt = CACurrentMediaTime()
            current = nil
            if picked.isEmpty && !Mist.shared.inputMode && Stage.shared.aura.mode == .attentive { Stage.shared.setMode(.ambient) }
        }
    }

    private func probe() {
        let p = Geo.mouse()
        guard let timer, !probing, p.distance(to: lastProbe) > 2 else { return }
        lastProbe = p
        probing = true
        let hold = ObjectIdentifier(timer), revision = cancelRevision
        queue.async {
            let r = self.resolve(p)
            DispatchQueue.main.async {
                self.probing = false
                guard let timer = self.timer, ObjectIdentifier(timer) == hold, self.cancelRevision == revision else { return }
                self.current = r
                if let r {
                    Stage.shared.frame("hover", target: r.target, rect: r.rect, style: r.kind == "window" ? .window : .element,
                                       label: self.hint ? "点一下或按 ␣ 问它 · \(r.label)" : r.label, hue: Hue.ion)
                } else { Stage.shared.clear("hover") }
            }
        }
    }

    func addCurrent() {
        let p = Geo.mouse()
        guard let c = current.flatMap({ $0.rect.contains(p) ? $0 : nil }) ?? resolve(p) else { return }
        if picked.contains(where: { $0.target.sameObject(as: c.target) }) { return }
        picked.append(c)
        Stage.shared.frame("pick\(picked.count)", target: c.target, rect: c.rect, style: c.kind == "window" ? .window : .element,
                           label: c.label, number: picked.count, hue: Hue.tide, marching: true)
    }

    /// ⌥ is still held and the user clicked (at `p`) or pressed Space: ask about what is framed (plus ⇧-picks) right
    /// here, without letting go first. A click adds the clicked thing; Space adds the framed thing only when nothing
    /// was ⇧-picked (the pointer is incidental then).
    func ask(at p: CGPoint?) {
        timer?.invalidate(); timer = nil
        InputWatch.shared.consumeHold()
        let under: Referent? = {
            if let p { return current.flatMap { $0.rect.contains(p) ? $0 : nil } ?? resolve(p) }
            return current ?? resolve(Geo.mouse())
        }()
        if let u = under, p != nil || picked.isEmpty, !picked.contains(where: { $0.target.sameObject(as: u.target) }) { picked.append(u) }
        Stage.shared.clear("hover")
        current = nil
        Stage.shared.ember.play(.nod)
        summon()
    }

    /// Lock the referents and open the mist input.
    /// From the orb, the pointer is on Genie itself, so only ⇧-picked referents count and the input opens under the orb.
    func summon(fromOrb: Bool = false) {
        Stage.shared.userActivity()
        let refs: [Referent]
        if !picked.isEmpty { refs = picked }
        else if !fromOrb, let c = current ?? resolve(Geo.mouse()) { refs = [c] }
        else { refs = [] }
        lock(refs)
        let near = fromOrb || refs.isEmpty ? nil : Geo.mouse() + CGPoint(x: 18, y: 26)
        Mist.shared.beginInput(referents: refs.map { ["label": $0.label, "kind": $0.kind] }, near: near)
    }

    func lock(_ refs: [Referent]) {
        released = nil
        clearLocked()
        Stage.shared.clear("hover")
        for i in 0..<picked.count { Stage.shared.clear("pick\(i + 1)") }
        picked.removeAll()
        locked = refs
        lockedAt = CACurrentMediaTime()
        for (i, r) in refs.enumerated() {
            Stage.shared.frame("ref\(i + 1)", target: r.target, rect: r.rect, style: r.kind == "window" ? .window : .element,
                               label: refs.count > 1 ? nil : r.label, number: refs.count > 1 ? i + 1 : nil, hue: Hue.tide)
        }
    }

    func clearLocked(after delay: Double = 0) {
        let n = locked.count
        let stamp = lockedAt
        let work = {
            guard self.lockedAt == stamp else { return }
            for i in 0..<max(n, 6) { Stage.shared.clear("ref\(i + 1)") }
            self.locked.removeAll()
        }
        if delay > 0 { DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work) } else { work() }
    }

    /// Unlike see.referents, the mic must never hit-test an incidental mouse position.
    func voiceReferents(now: CFTimeInterval = CACurrentMediaTime()) -> [Referent] {
        if !picked.isEmpty { return picked }
        if let current { return [current] }
        if !locked.isEmpty && (Mist.shared.inputMode || now - lockedAt < 30) { return locked }
        if let released, now - releasedAt < 1 { return [released] }
        released = nil
        return []
    }

    /// What "this" means right now for a spoken request: freshly locked or ⇧-picked referents, else what the pointer is over.
    func currentReferents() -> [Referent] {
        if !picked.isEmpty { return picked }
        if !locked.isEmpty && CACurrentMediaTime() - lockedAt < 30 { return locked }
        if let c = current { return [c] }
        return resolve(Geo.mouse()).map { [$0] } ?? []
    }

    func cancelPicks() {
        cancelRevision += 1
        released = nil
        current = nil
        Stage.shared.clear("hover")
        for i in 0..<picked.count { Stage.shared.clear("pick\(i + 1)") }
        picked.removeAll()
        if timer == nil && !Mist.shared.inputMode && Stage.shared.aura.mode == .attentive { Stage.shared.setMode(.ambient) }
    }

    /// Element if it is a meaningful control; otherwise the window under the point.
    static func hitTest(_ p: CGPoint) -> Referent? {
        let win = Windows.window(at: p, titles: true)
        if AX.trusted, let el = AX.element(at: p), AX.pid(el) != Windows.ownPid, let f = AX.frame(el) {
            let role = AX.string(el, kAXRoleAttribute) ?? ""
            let winArea = win?.frame.area ?? .infinity
            let secure = AX.string(el, kAXSubroleAttribute) == "AXSecureTextField"
            let selection = secure ? nil : AX.string(el, kAXSelectedTextAttribute)
            let meaningful = AX.interestingRoles.contains(role) && role != "AXWebArea"
                && (f.area < winArea * 0.6 || selection?.isEmpty == false) && f.width > 4 && f.height > 4
            if meaningful {
                let roleDesc = AX.string(el, kAXRoleDescriptionAttribute) ?? role
                let l = AX.label(el)
                let editable = ["AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"].contains(role)
                let v = editable || secure ? "" : AX.string(el, kAXValueAttribute) ?? ""
                let text = l.isEmpty ? String(v.prefix(24)) : l
                var info = AX.describe(el)
                if let selection, !selection.isEmpty {
                    info["selection"] = String(selection.prefix(600))
                }
                if let w = win { info["window"] = w.json }
                return Referent(target: .element(info.str("el") ?? ""), rect: f, kind: "element",
                                label: text.isEmpty ? roleDesc : "\(roleDesc) “\(text.prefix(24))”", info: info)
            }
        }
        if let w = win {
            return Referent(target: .window(w.id), rect: w.frame, kind: "window", label: w.displayName, info: w.json)
        }
        return nil
    }
}
