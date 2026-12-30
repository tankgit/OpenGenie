import AppKit

/// Method table for requests from genie-core. Completions are delivered on the main thread.
enum Router {
    typealias Reply = (Result<[String: Any], HandsError>) -> Void
    private static let seeQueue = DispatchQueue(label: "genie.see", qos: .userInitiated, attributes: .concurrent)
    static var hiddenApps: [NSRunningApplication] = []
    /// Calls where Genie actually looks at what is on screen (not bookkeeping like the window list).
    static let looking: Set<String> = ["see.screenshot", "see.ocr", "see.ax_tree", "see.read_text", "see.element_at",
                                       "see.describe", "see.selection"]

    static func status() -> [String: Any] {
        [
            "version": Updater.shared.currentVersion, "build": Updater.shared.currentBuild,
            "app_pid": Int(getpid()), "core_pid": Bridge.shared.corePID ?? 0,
            "core_managed": Bridge.shared.managed, "core_connected": Bridge.shared.isConnected,
            "mist_cancellable_fade": true,
            "voice_retry_visible": Mist.shared.showingVoiceRetry,
            "voice_pointing": VoiceSession.shared.pointingOn,
            "orb_mode": Stage.shared.aura.mode.rawValue,
            "orb_thinking": Stage.shared.dust.has("think"),
            "orb_dragging": OrbHandle.shared.dragging,
            "ax": AX.trusted,
            "screen": Capture.permitted,
            "hands": Hands.shared.enabled,
            "voice": VoiceIO.shared.running,
            "hearing": VoiceIO.shared.listening,
            "ears": !VoiceIO.shared.deaf,   // 听 is on (whether or not a session is running right now)
            "displays": NSScreen.screens.map { ["frame": Geo.toCG($0.frame).jsonArray, "visible": Geo.visibleFrame(of: $0).jsonArray,
                                                 "scale": Double($0.backingScaleFactor)] },
            "pointer": Geo.mouse().jsonArray,
            // how long nobody touched the Mac, and whether the screen is locked: "away" for the Feishu bot (docs/10)
            "idle": CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: UInt32.max)!),
            "locked": screenLocked,
        ]
    }

    static var screenLocked: Bool {
        guard let d = CGSessionCopyCurrentDictionary() as? [String: Any] else { return false }
        if let b = d["CGSSessionScreenIsLocked"] as? Bool { return b }
        return (d["CGSSessionScreenIsLocked"] as? Int ?? 0) != 0
    }

    static func handle(_ method: String, _ p: [String: Any], _ reply: @escaping Reply) {
        if method == "debug.batch" { DebugWindow.shared.receive(p) { reply(.success([:])) }; return }
        if method.hasPrefix("act.") { Hands.shared.run(method, p, completion: reply); return }
        if method == "voice.start" { VoiceSession.shared.start(p, reply: reply); return }
        // Diagnostics / brain: open the settings window, or run a settings call through the app → core loop (docs/07).
        if method == "sys.settings_open" { SettingsWindow.shared.show(section: p.str("section")); reply(.success([:])); return }
        if method == "settings.call" {
            CoreLink.shared.call(p.str("method") ?? "", p.dict("params") ?? [:]) { r in
                switch r {
                case .success(let v): reply(.success(["result": v]))
                case .failure(let e): reply(.failure(e))
                }
            }
            return
        }
        if method == "ui.card_read" {
            guard !screenLocked else { reply(.failure(.bad("screen locked"))); return }
            guard let id = p.str("id"), !id.isEmpty, id != "*", id != "all" else {
                reply(.failure(.bad("single card id required"))); return
            }
            Cards.shared.read(id, offset: max(0, p.int("offset") ?? 0), preview: p.bool("preview") == true) {
                reply(.success($0))
            }
            return
        }
        if method == "ui.card_health" {   // the AI checks the card it made: errors, requests, sources, a picture
            Cards.shared.status(p.str("id") ?? "", snapshot: p.bool("snapshot") ?? false) { reply(.success($0)) }
            return
        }
        if method == "sys.record_start" { Recorder.shared.start(p, reply: reply); return }
        if method == "sys.record_stop" { Recorder.shared.stop(p, reply: reply); return }
        if method == "see.referents" {
            // Hit-testing touches AX; resolve on the main thread (it is quick) so picks/locks are consistent.
            let refs = Pointing.shared.currentReferents()
            reply(.success(["referents": refs.map { $0.json }, "pointer": Geo.mouse().jsonArray]))
            if let r = refs.first, Pointing.shared.locked.isEmpty {
                Stage.shared.frame("ref1", target: r.target, rect: r.rect, style: r.kind == "window" ? .window : .element,
                                   label: r.label, hue: Hue.tide, ttl: 8)
            }
            return
        }
        if Router.looking.contains(method) { Stage.shared.ember.peek() }   // the detective look while it reads the screen
        if method.hasPrefix("vault.") { vault(method, p, reply); return }   // 密钥库: Keychain + Touch ID (Vault.swift)
        if method.hasPrefix("secret.") { secret(method, p, reply); return }   // genie-core's own credentials (Feishu)
        if method == "lib.extract" {   // the info library wants the words in a file (OCR / PDF / document text)
            seeQueue.async {
                let r: Result<[String: Any], HandsError>
                do { r = .success(try Extract.text(p.str("path") ?? "")) } catch let e as HandsError { r = .failure(e) }
                catch { r = .failure(HandsError(code: "extract_failed", message: error.localizedDescription)) }
                DispatchQueue.main.async { reply(r) }
            }
            return
        }
        if method.hasPrefix("see.") {
            seeQueue.async {
                let r: Result<[String: Any], HandsError>
                do { r = .success(try see(method, p)) } catch let e as HandsError { r = .failure(e) }
                catch { r = .failure(HandsError(code: "error", message: "\(error)")) }
                DispatchQueue.main.async { reply(r) }
            }
            return
        }
        do { reply(.success(try main(method, p, reply))) }
        catch let e as HandsError { reply(.failure(e)) }
        catch { reply(.failure(HandsError(code: "error", message: "\(error)"))) }
    }

    // MARK: vault.* (密钥库): values stay in the Keychain; reading one always asks the user first

    /// One Touch ID question at a time: a second request waits for the first to be answered.
    private static var vaultBusy = false
    private static var vaultQueue: [() -> Void] = []

    private static func vault(_ m: String, _ p: [String: Any], _ reply: @escaping Reply) {
        let id = p.str("id") ?? ""
        let fail = { (f: Vault.Failure) in reply(.failure(f.hands)) }
        switch m {
        case "vault.method":
            reply(.success(["method": Vault.method() ?? ""]))
        case "vault.store":   // {id, value, label}: saving needs no unlock
            guard !id.isEmpty, let v = p.str("value"), !v.isEmpty else { reply(.failure(.bad("id and value required"))); return }
            do { try Vault.store(id, value: v, label: p.str("label") ?? id); reply(.success(["ok": true])) }
            catch let f as Vault.Failure { fail(f) } catch { reply(.failure(.bad("\(error)"))) }
        case "vault.delete":
            do { try Vault.delete(id); reply(.success(["ok": true])) }
            catch let f as Vault.Failure { fail(f) } catch { reply(.failure(.bad("\(error)"))) }
        case "vault.exists":
            reply(.success(["exists": Vault.exists(id)]))
        case "vault.reveal", "vault.copy", "vault.paste":
            // {id, reason, use?}: ask (Touch ID / password), then hand the value back (reveal), put it on the
            // clipboard for a while (copy), or paste it where the cursor is (paste). Never logged.
            let reason = String((p.str("reason") ?? "Genie 想用一条密钥").prefix(140))
            let run = {
                Vault.reveal(id, reason: reason) { r in
                    defer { vaultBusy = false; if !vaultQueue.isEmpty { vaultQueue.removeFirst()() } }
                    switch r {
                    case .failure(let f): fail(f)
                    case .success(let v):
                        switch m {
                        case "vault.copy":
                            let secs = p.num("seconds") ?? 30
                            Vault.copy(v, seconds: secs)
                            reply(.success(["ok": true, "seconds": secs]))
                        case "vault.paste":
                            do { try Vault.paste(v); reply(.success(["ok": true])) } catch { reply(.failure(.bad("\(error)"))) }
                        default:
                            reply(.success(["value": v]))
                        }
                    }
                }
            }
            if vaultBusy { vaultQueue.append { vaultBusy = true; run() } } else { vaultBusy = true; run() }
        default:
            reply(.failure(.bad("unknown vault method \(m)")))
        }
    }

    // MARK: secret.* — credentials genie-core needs unattended (the Feishu bot's App Secret, docs/10)

    private static func secret(_ m: String, _ p: [String: Any], _ reply: @escaping Reply) {
        let name = p.str("name") ?? ""
        guard name.hasPrefix("feishu."), name.count < 80 else { reply(.failure(.bad("not a secret genie-core may keep: \(name)"))); return }
        do {
            switch m {
            case "secret.get": reply(.success(["value": try Vault.appSecret(name) ?? ""]))
            case "secret.set":
                guard let v = p.str("value"), !v.isEmpty else { reply(.failure(.bad("value required"))); return }
                try Vault.setAppSecret(name, v)
                reply(.success(["ok": true]))
            case "secret.delete": try Vault.deleteAppSecret(name); reply(.success(["ok": true]))
            default: reply(.failure(.bad("unknown secret method \(m)")))
            }
        } catch let f as Vault.Failure { reply(.failure(f.hands)) } catch { reply(.failure(.bad("\(error)"))) }
    }

    // MARK: see.* (background)

    private static func rect(_ p: [String: Any], _ key: String = "target") throws -> (Target, CGRect) {
        guard let t = Target.parse(p[key]) else { throw HandsError.bad("missing \(key)") }
        guard let r = t.resolve() else { throw HandsError.stale() }
        return (t, r)
    }

    private static func see(_ m: String, _ p: [String: Any]) throws -> [String: Any] {
        switch m {
        case "see.windows":
            let wins = Windows.list(titles: p.bool("titles") ?? true)
            return ["windows": wins.map { $0.json }, "pointer": Geo.mouse().jsonArray]
        case "see.window":
            guard let id = p.int("win"), let w = Windows.info(CGWindowID(id)) else { throw HandsError.stale("window") }
            var result = w.json
            if p.bool("skydive_layout") == true {
                result["layout_ready"] = Windows.layoutWindow(w) != nil
            }
            return result
        case "see.frontmost":
            var front = Windows.frontmost()
            if p.bool("skydive_document") == true, let pid = front.int("pid"),
               let w = front["window"] as? [String: Any], let id = w.int("win"),
               let focused = AX.element(AX.app(pid_t(pid)), kAXFocusedWindowAttribute),
               AX.frame(focused) == Windows.frame(of: CGWindowID(id)),
               let name = AX.fileName(focused, attribute: kAXDocumentAttribute) {
                front["document_name"] = name
            }
            if p.bool("skydive") == true, let f = AX.focusedElement() {
                // richer focused-element info for the LivePilot planner (selection, full value length, title/desc)
                var fd = AX.describe(f)
                if let sel = AX.selectedText() { fd["selected_text"] = String(sel.prefix(2000)) }
                if let r = AX.selectedRange(f) { fd["range"] = r }
                if let v = AX.string(f, kAXValueAttribute) { fd["value_len"] = v.count }
                fd["title"] = AX.string(f, kAXTitleAttribute) ?? ""
                fd["desc"] = AX.string(f, kAXDescriptionAttribute) ?? ""
                front["focused"] = fd
            }
            return front
        case "see.ax_elements":
            return AXDump.dump(target: Target.parse(p["target"]), maxNodes: p.int("max_nodes") ?? 700,
                               maxDepth: p.int("max_depth") ?? 18)
        case "see.pointer":
            let pt = Geo.mouse()
            var d: [String: Any] = ["point": pt.jsonArray]
            if let r = Pointing.hitTest(pt) { d["referent"] = r.json }
            return d
        case "see.element_at":
            let pt = CGPoint(json: p["point"]) ?? Geo.mouse()
            guard let el = AX.element(at: pt) else { throw HandsError.stale("element") }
            var d = AX.describe(el)
            if p.bool("skydive_visible") == true {
                d["point"] = pt.jsonArray
                d["file_name"] = AX.fileName(el, attribute: kAXURLAttribute)
            }
            if let w = Windows.window(at: pt) { d["window"] = w.json }
            return d
        case "see.ax_tree":
            let max = p.int("max") ?? 150
            var root: AXUIElement?
            if let t = Target.parse(p["target"]) {
                switch t {
                case .element(let h): root = AXRegistry.shared.get(h)
                case .window(let id): root = Windows.axWindow(id)
                default: break
                }
            } else if let app = NSWorkspace.shared.frontmostApplication {
                root = AX.element(AX.app(app.processIdentifier), kAXFocusedWindowAttribute) ?? AX.app(app.processIdentifier)
            }
            guard let r = root else { throw HandsError.stale("tree root") }
            let clip = p.bool("skydive_visible") == true ? AX.viewport(of: r) : nil
            let lines = AX.tree(r, maxNodes: max, viewport: clip)
            return ["lines": lines, "count": lines.count, "truncated": lines.count >= max]
        case "see.describe":
            guard case .element(let h)? = Target.parse(p["target"]), let el = AXRegistry.shared.get(h) else { throw HandsError.stale("element") }
            var d = AX.describe(el)
            if p.bool("skydive_visible") == true, let clip = AX.viewport(of: el) {
                d["viewport"] = clip.isEmpty ? [0, 0, 0, 0] : clip.jsonArray
                d["file_name"] = AX.fileName(el, attribute: kAXURLAttribute)
            }
            return d
        case "see.read_text":
            let (t, r) = try rect(p)
            var text = ""
            if case .element(let h) = t, let el = AXRegistry.shared.get(h) {
                text = AX.string(el, kAXValueAttribute) ?? ""
                if text.isEmpty { text = collectText(el, limit: 8000) }
            } else if case .window(let id) = t, let w = Windows.axWindow(id) {
                text = collectText(w, limit: 8000)
            }
            return ["text": text, "rect": r.jsonArray, "source": text.isEmpty ? "none" : "ax",
                    "hint": text.isEmpty ? "no accessible text; try see_ocr or see_screenshot" : ""]
        case "see.selection":
            return ["text": AX.selectedText() ?? "", "frontmost": NSWorkspace.shared.frontmostApplication?.localizedName ?? ""]
        case "see.screenshot", "see.ocr":
            return try awaitSync {
                let r: CGRect
                if let t = Target.parse(p["target"]) {
                    guard let rr = t.resolve() else { throw HandsError.stale() }
                    r = rr.width < 4 ? rr.insetBy(dx: -200, dy: -150) : rr
                } else {
                    guard let s = Geo.screen(containing: Geo.mouse()) else { throw HandsError.stale("screen") }
                    r = Geo.toCG(s.frame)
                }
                guard Capture.permitted else { throw HandsError(code: "no_permission", message: "Screen Recording permission not granted") }
                // the user closed Genie's eyes in settings (tests that film Genie itself still may look)
                if !Prefs.eyes && !(p.bool("include_self") ?? false) {
                    throw HandsError(code: "eyes_closed", message: "用户在设置里关掉了 Genie 的眼睛（「看」）：现在不能截图或识别屏幕文字。可以用 see_ax_tree / see_read_text 读界面元素；确实需要看画面时请用户打开「看」。")
                }
                if m == "see.ocr" {
                    let lines = try await Capture.ocr(r)
                    return ["lines": lines, "rect": r.jsonArray]
                }
                let hideCursor = p.bool("skydive_hide_cursor") == true
                let shot = try await Capture.region(r, maxDim: CGFloat(p.num("max_dim") ?? 1568),
                                                    includeSelf: p.bool("include_self") ?? false, showCursor: !hideCursor)
                var result: [String: Any] = ["jpeg_b64": shot.jpeg.base64EncodedString(), "rect": shot.rect.jsonArray,
                                             "pixels": [shot.pixelSize.width, shot.pixelSize.height]]
                if hideCursor { result["cursor_hidden"] = true }
                return result
            }
        default:
            throw HandsError.bad("unknown method \(m)")
        }
    }

    private static func collectText(_ root: AXUIElement, limit: Int) -> String {
        var out = ""
        var queue: [AXUIElement] = [root]
        var seen = 0
        while !queue.isEmpty && out.count < limit && seen < 3000 {
            let el = queue.removeFirst(); seen += 1
            let role = AX.string(el, kAXRoleAttribute) ?? ""
            if ["AXStaticText", "AXTextArea", "AXTextField", "AXHeading", "AXLink", "AXButton", "AXCell"].contains(role) {
                let v = AX.string(el, kAXValueAttribute) ?? AX.label(el)
                if !v.isEmpty { out += v + "\n" }
            }
            queue.append(contentsOf: AX.children(el))
        }
        return String(out.prefix(limit))
    }

    /// Bridges an async capture into the synchronous background handler.
    private static func awaitSync(_ body: @escaping () async throws -> [String: Any]) throws -> [String: Any] {
        let sem = DispatchSemaphore(value: 0)
        var result: Result<[String: Any], Error> = .failure(HandsError.bad("timeout"))
        Task.detached { do { result = .success(try await body()) } catch { result = .failure(error) }; sem.signal() }
        _ = sem.wait(timeout: .now() + 20)
        switch result {
        case .success(let d): return d
        case .failure(let e as HandsError): throw e
        case .failure(let e): throw HandsError(code: "capture_failed", message: e.localizedDescription)
        }
    }

    // MARK: show.* / ui.* / hands.* (main thread)

    private static func target(_ p: [String: Any]) throws -> (Target, CGRect) {
        guard let t = Target.parse(p["target"]) else { throw HandsError.bad("missing target") }
        guard let r = t.resolve() else { throw HandsError.stale() }
        return (t, r)
    }

    private static func main(_ m: String, _ p: [String: Any], _ reply: @escaping Reply) throws -> [String: Any] {
        let stage = Stage.shared
        let ttl = p.num("ttl")
        let hue = Hue.named(p.str("hue"))
        switch m {
        case "sys.status":
            var info = status()
            if p.bool("ops_group") == true { info["group_input"] = String(Hands.shared.physicalInput) }
            return info
        case "settings.reply": CoreLink.shared.reply(p); return [:]
        case "sys.core_status": CoreLink.shared.update(p); return [:]
        case "sys.task_state":
            NotificationCenter.default.post(name: .genieTaskState, object: p)
            return [:]

        case "show.frame":
            let (t, r) = try target(p)
            let key = p.str("key") ?? "f\(Int.random(in: 1000...9999))"
            let style: Stage.FrameStyle = Stage.FrameStyle(rawValue: p.str("style") ?? "") ?? {
                switch t { case .window: return .window; case .element, .focused, .caret: return .element; default: return .region }
            }()
            var label = p.str("label")
            if label == nil, case .window(let id) = t { label = Windows.info(id)?.displayName }
            stage.frame(key, target: t, rect: r, style: style, label: label, number: p.int("number"), hue: hue,
                        marching: p.bool("marching") ?? false, ttl: ttl ?? 8)
            return ["key": key, "rect": r.jsonArray]
        case "show.point", "show.underline", "show.scan", "show.outline":
            let (t, r) = try target(p)
            let key = p.str("key") ?? "\(m.dropFirst(5))\(Int.random(in: 1000...9999))"
            switch m {
            case "show.point": stage.point(key, target: t, rect: r, hue: hue, ttl: ttl ?? 6)
            case "show.underline": stage.underline(key, target: t, rect: r, hue: hue, ttl: ttl ?? 6)
            case "show.outline": stage.outline(key, target: t, rect: r, hue: hue, ttl: ttl ?? 6)
            default: stage.scan(key, target: t, rect: r, hue: p.str("hue") == nil ? Hue.tide : hue, ttl: ttl ?? 2.4)
            }
            return ["key": key]
        case "show.glyph":
            let text = p.str("text") ?? "✓"
            let at: CGPoint = CGPoint(json: p["at"]) ?? (Target.parse(p["target"])?.resolve().map { CGPoint(x: $0.maxX + 20, y: $0.minY - 16) })
                ?? stage.emberCenter + CGPoint(x: 0, y: 42)
            stage.glyph(p.str("key") ?? "glyph", text: text, center: at, cell: CGFloat(p.num("cell") ?? 4), hue: hue, ttl: ttl ?? 1.6)
            return [:]
        case "show.keycap":
            stage.keycap(p.str("combo") ?? "", near: CGPoint(json: p["at"]) ?? Geo.mouse(), ttl: ttl ?? 1.4)
            return [:]
        case "show.hand":
            let pt = CGPoint(json: p["at"]) ?? (Target.parse(p["target"])?.resolvePoint()) ?? Geo.mouse()
            stage.hand(at: pt, hue: hue)
            if let t = ttl { DispatchQueue.main.asyncAfter(deadline: .now() + t) { stage.hideHand() } }
            return [:]
        case "show.ripple":
            stage.ripple(at: CGPoint(json: p["at"]) ?? Geo.mouse(), hue: hue)
            return [:]
        case "show.clear":
            if let k = p.str("key") { stage.clear(k) } else { stage.clear(); stage.hideHand() }
            return [:]
        case "show.mode":
            guard let mode = Aura.Mode(rawValue: p.str("mode") ?? "") else { throw HandsError.bad("unknown mode") }
            stage.setMode(mode)
            return [:]
        case "show.flinch":
            stage.flinch(); return [:]
        case "sys.cancel":
            // Same as the user pressing Esc: the core cancels every running or waiting task.
            Bridge.shared.emit("user.cancel", [:])
            return [:]
        case "sys.senses":
            // The quiet tool: mute senses for a while (0 = until the user turns them back on). No `mute` reads state.
            guard let app = NSApp.delegate as? AppDelegate else { throw HandsError.bad("app not ready") }
            let names = (p["mute"] as? [String]) ?? []
            guard !names.isEmpty else { return app.senseState() }
            return app.muteSenses(names, seconds: p.num("seconds") ?? 0)
        case "sys.clock":
            return ["now": CACurrentMediaTime()]
        case "sys.hide_others":
            // Clean stage for demos: hide every regular app except the ones named (bundle ids or names).
            let keep = Set((p["keep"] as? [String]) ?? [])
            var hidden: [String] = []
            for app in NSWorkspace.shared.runningApplications where app.activationPolicy == .regular && !app.isHidden {
                let id = app.bundleIdentifier ?? "", name = app.localizedName ?? ""
                if keep.contains(id) || keep.contains(name) || app.processIdentifier == ProcessInfo.processInfo.processIdentifier { continue }
                if app.hide() { hidden.append(id.isEmpty ? name : id); Router.hiddenApps.append(app) }
            }
            return ["hidden": hidden]
        case "sys.unhide":
            Router.hiddenApps.forEach { $0.unhide() }
            let n = Router.hiddenApps.count
            Router.hiddenApps.removeAll()
            return ["unhidden": n]
        case "show.emote":
            guard let e = Ember.Emote(rawValue: p.str("name") ?? "") else { throw HandsError.bad("unknown emote") }
            stage.ember.play(e); return [:]
        case "show.act":   // an idle act now (docs/02 §5.7): music sing read game juggle bubble coffee stars yoyo stretch
            if let e = PluginActs.entry(p.str("name") ?? "") {   // or a plugin's (plugin:<id>:<act>, docs/11 §4.2)
                stage.ember.perform(e, seconds: p.num("seconds"))
                return ["act": e.id, "base": e.base.rawValue]
            }
            guard let a = Ember.Act(rawValue: p.str("name") ?? "") else { throw HandsError.bad("unknown act") }
            stage.ember.perform(a, seconds: p.num("seconds") ?? Prefs.idleActLength)
            return ["act": a.rawValue]

        case "ui.card":
            guard let spec = p.dict("card") else { throw HandsError.bad("card spec required") }
            var anchor: CGRect?
            if let a = p["anchor"] ?? spec["anchor"], let t = Target.parse(a) { anchor = t.resolve() }
            // wake: false = a quiet redraw (a job's progress): a tucked card stays tucked
            let id = Cards.shared.show(id: p.str("id"), spec: spec, anchor: anchor, wake: p.bool("wake") ?? true)
            return ["id": id]
        case "ui.card_patch":
            guard let id = p.str("id"), let ops = p["ops"] as? [Any] else { throw HandsError.bad("id and ops required") }
            guard Cards.shared.contains(id) else { return ["id": id, "ok": false] }
            Cards.shared.patch(id, ops: ops)
            return ["id": id]
        case "ui.card_close":
            if let id = p.str("id") {
                let existed = Cards.shared.contains(id)
                Cards.shared.close(id, mode: p.str("mode") ?? "dissolve")
                return ["closed": existed && !Cards.shared.contains(id) ? 1 : 0]
            }
            let keep = Set((p["keep"] as? [String]) ?? [])
            let count = Cards.shared.panels.count
            Cards.shared.closeAll(except: keep)
            return ["closed": count - Cards.shared.panels.count, "remaining": Cards.shared.panels.count]
        case "ui.services":   // genie-core: where the card services listen (svc://name → http://127.0.0.1:port)
            var m: [String: String] = [:]
            (p.dict("map") ?? [:]).forEach { if let v = $0.value as? String { m[$0.key] = v } }
            Cards.shared.setServices(m)
            return [:]
        case "plugins.push":   // docs/11: genie-core's plugin themes (and anything else plugins put in the app)
            if let th = p["themes"] as? [[String: Any]] { Theme.setPlugins(th) }
            if let ap = p["appearance"] as? [String: Any] { PluginActs.set(ap["idleActs"] as? [[String: Any]] ?? []) }   // §4.2
            return [:]
        case "cards.preset_place":   // docs/11 §5: a plugin card set → saved cards (+ a collection) on the desktop
            return try Cards.shared.placePreset(p)
        case "cards.preset_remove":   // its plugin was uninstalled and the user chose to remove its cards
            return ["removed": Cards.shared.removePresets(prefix: p.str("origin_prefix") ?? "")]
        case "ui.cards":   // every card on screen, with its title (the brain's context and its close-all)
            if p.bool("skydive") == true {
                return ["cards": Cards.shared.list().map { card -> [String: Any] in
                    var item = card
                    if let id = card.str("id"), let rect = Cards.shared.frame(of: id) { item["frame"] = rect.jsonArray }
                    return item
                }]
            }
            return ["cards": Cards.shared.list()]
        case "ui.say":
            let near: CGPoint? = CGPoint(json: p["at"])
            if let tts = p.bool("tts") { Mist.shared.tts = tts }
            Mist.shared.say(p.str("text") ?? "", near: near, voice: p.bool("voice") ?? true,
                            operation: p.str("operation"))
            return [:]
        case "ui.choices":
            let items = (p["items"] as? [[String: Any]]) ?? []
            Mist.shared.choices(id: p.str("id") ?? "q_\(Int.random(in: 1000...9999))", items: items, prompt: p.str("prompt"))
            return [:]
        case "ui.choices_clear":
            Mist.shared.clearChoices(id: p.str("id"))
            return [:]
        case "app.answer":   // the user answered one of the app's own questions out loud (Mist.speak with ask)
            guard let id = p.str("id") else { throw HandsError.bad("id required") }
            Mist.shared.answered(id: id, action: p.dict("action") ?? [:])
            return [:]
        case "ui.status":
            if p.str("source") == "voice.connection" { Mist.shared.voiceRetry(p.str("text")) }
            else { Mist.shared.status(p.str("text")) }
            return [:]
        case "ui.input":
            Pointing.shared.summon()
            return [:]
        case "ui.referents_clear":
            Pointing.shared.clearLocked(after: p.num("after") ?? 0)
            return [:]

        case "voice.stop": VoiceSession.shared.stop(); return [:]
        case "voice.inject":
            guard VoiceIO.shared.running else { throw HandsError(code: "not_running", message: "voice session is not running") }
            guard let path = p.str("path") else { throw HandsError.bad("path required") }
            do { return ["duration": try VoiceIO.shared.inject(path)] }
            catch { throw HandsError.bad("inject failed: \(error)") }
        case "voice.play": return VoiceSession.shared.play(p)
        case "voice.text": VoiceSession.shared.text(p.str("text") ?? ""); return [:]
        case "voice.turn_end": VoiceSession.shared.turnEnd(); return [:]
        case "voice.flush": VoiceSession.shared.flush(); return [:]

        case "hands.begin_task": Hands.shared.beginTask(); return [:]
        case "hands.end_task": Hands.shared.endTask(); return [:]
        case "hands.resume": Hands.shared.resume(); return [:]
        case "hands.cancel":
            Hands.shared.interrupt(.cancel)
            return [:]
        default:
            throw HandsError.bad("unknown method \(m)")
        }
    }
}
