import AppKit
import ApplicationServices

/// Serialized AX tree for the LivePilot planner (`see.ax_elements`).
///
/// The core process (launchd) has no Accessibility / Screen-Recording trust of its own — TCC lives in
/// this app — so the planner's observation has to be produced here and shipped over the bridge as
/// plain JSON: window roots (focused + floating panels/dialogs + companion), the nodes of each tree
/// (role/title/value/frame/state + an `el_N` handle for every element the planner may act on), and the
/// items of any open menus (context menus / submenus) with their full path.
enum AXDump {
    static let auxSubroles: Set<String> = ["AXSystemFloatingWindow", "AXFloatingWindow", "AXDialog", "AXSystemDialog",
                                           "AXSheet", "AXPanel", "AXPopUpWindow", "AXDrawer"]
    static let auxRoles: Set<String> = ["AXSheet", "AXDialog"]
    static let auxLabels: [String: String] = ["AXSystemFloatingWindow": "浮动窗口", "AXFloatingWindow": "浮动窗口",
                                              "AXDialog": "对话框", "AXSystemDialog": "对话框", "AXSheet": "表单",
                                              "AXPanel": "面板", "AXPopUpWindow": "弹出窗口", "AXDrawer": "抽屉"]
    static let interactive: Set<String> = ["AXButton", "AXCheckBox", "AXRadioButton", "AXMenuButton", "AXPopUpButton",
                                           "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider",
                                           "AXTab", "AXLink", "AXMenuItem", "AXDisclosureTriangle", "AXIncrementor",
                                           "AXColorWell", "AXSwitch"]
    static let textRoles: Set<String> = ["AXStaticText", "AXHeading"]
    static let selectRoles: Set<String> = ["AXRow", "AXCell", "AXImage", "AXOutline"]
    /// Roles whose nodes get a stable `el_N` handle (the planner can axpress/axset/click them by handle).
    static let handleRoles: Set<String> = interactive.union(textRoles).union(selectRoles).union(["AXMenuBarItem"])

    struct Root {
        let el: AXUIElement
        let frame: CGRect?
        let prefix: String
        let aux: Bool
        let title: String
    }

    /// AXValue as a JSON value: String / Bool / Int / Double (or nil).
    static func rawValue(_ el: AXUIElement) -> Any? {
        guard let v = AX.attr(el, kAXValueAttribute) else { return nil }
        if let s = v as? String { return s }
        if CFGetTypeID(v) == CFBooleanGetTypeID() { return (v as! NSNumber).boolValue }
        if let n = v as? NSNumber {
            let t = String(cString: n.objCType)
            if t == "d" || t == "f" { return n.doubleValue }
            return n.intValue
        }
        return nil
    }

    private static func clip(_ s: String, _ n: Int = 400) -> String {
        s.count > n ? String(s.prefix(n)) : s
    }

    private static func node(_ el: AXUIElement, maxDepth: Int, depth: Int, budget: inout Int) -> [String: Any] {
        budget -= 1
        var d: [String: Any] = [:]
        let role = AX.string(el, kAXRoleAttribute) ?? ""
        d["role"] = role
        if let s = AX.string(el, kAXSubroleAttribute), !s.isEmpty { d["subrole"] = s }
        if let s = AX.string(el, kAXTitleAttribute), !s.isEmpty { d["title"] = clip(s) }
        if let s = AX.string(el, kAXDescriptionAttribute), !s.isEmpty { d["desc"] = clip(s) }
        if let v = rawValue(el) {
            if let s = v as? String { d["value"] = clip(s, 600) } else { d["value"] = v }
        }
        if let s = AX.string(el, kAXPlaceholderValueAttribute), !s.isEmpty { d["ph"] = clip(s, 120) }
        if let s = AX.string(el, "AXIdentifier"), !s.isEmpty { d["ident"] = clip(s, 80) }
        if let f = AX.frame(el) { d["frame"] = f.jsonArray }
        if AX.bool(el, kAXFocusedAttribute) == true { d["focused"] = true }
        if AX.bool(el, kAXEnabledAttribute) == false { d["enabled"] = false }
        if let sel = AX.bool(el, kAXSelectedAttribute) { d["selected"] = sel }
        if role == "AXSlider" {
            if let v = AX.attr(el, "AXMinValue") as? NSNumber { d["vmin"] = v.doubleValue }
            if let v = AX.attr(el, "AXMaxValue") as? NSNumber { d["vmax"] = v.doubleValue }
        }
        if handleRoles.contains(role) { d["el"] = AXRegistry.shared.register(el) }
        if depth < maxDepth && budget > 0 {
            let kids = AX.children(el)
            if !kids.isEmpty {
                var out: [[String: Any]] = []
                for c in kids.prefix(80) {
                    if budget <= 0 { break }
                    out.append(node(c, maxDepth: maxDepth, depth: depth + 1, budget: &budget))
                }
                if !out.isEmpty { d["kids"] = out }
            }
        }
        return d
    }

    private static func cleanTitle(_ s: String?) -> String {
        (s ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The windows to walk besides (or instead of) the focused one, mirroring the backend's rules:
    /// floating panels / dialogs / sheets get an aux prefix and are ranked first; when the focused
    /// window is itself an aux panel, the app's largest standard window is added as a companion.
    private static func roots(app: AXUIElement, focused: AXUIElement, wins: [AXUIElement]) -> [Root] {
        let fRole = AX.string(focused, kAXRoleAttribute) ?? ""
        let fSub = AX.string(focused, kAXSubroleAttribute) ?? ""
        let focusedIsAux = auxSubroles.contains(fSub) || auxRoles.contains(fRole)
        var screenArea: CGFloat = 0
        if let s = NSScreen.screens.first { screenArea = s.frame.width * s.frame.height }
        var aux: [Root] = []
        var companion: [Root] = []
        for w in wins {
            if CFEqual(w, focused) { continue }
            let role = AX.string(w, kAXRoleAttribute) ?? ""
            let sub = AX.string(w, kAXSubroleAttribute) ?? ""
            if AX.bool(w, kAXMinimizedAttribute) == true || AX.bool(w, "AXHidden") == true { continue }
            guard let fr = AX.frame(w), fr.width >= 40, fr.height >= 24 else { continue }
            if screenArea > 0 && fr.width * fr.height > 0.92 * screenArea { continue }
            let t = cleanTitle(AX.string(w, kAXTitleAttribute))
            let title = t.isEmpty ? (cleanTitle(AX.string(w, kAXDescriptionAttribute)).isEmpty ? "无标题" : cleanTitle(AX.string(w, kAXDescriptionAttribute))) : t
            if auxSubroles.contains(sub) || auxRoles.contains(role) {
                if aux.count < 2 {
                    let label = auxLabels[sub] ?? auxLabels[role] ?? "浮动窗口"
                    aux.append(Root(el: w, frame: fr, prefix: "[\(label)「\(title)」] ", aux: true, title: title))
                }
            } else if focusedIsAux && role == "AXWindow" && fr.width >= 200 && fr.height >= 150 && companion.isEmpty {
                companion.append(Root(el: w, frame: fr, prefix: "[窗口「\(title)」] ", aux: false, title: title))
            }
        }
        return aux + companion
    }

    /// Items of currently open AXMenu subtrees (context menus / submenus) with their paths.
    /// Never walks AXMenuBar (the app's global menu bar is not an open menu).
    private static func menuItems(pid: pid_t, extraRoots: [AXUIElement], maxItems: Int = 80) -> [[String: Any]] {
        var out: [[String: Any]] = []
        var seen = Set<String>()
        var focusedRoots: [AXUIElement] = []

        func addRoot(_ el: AXUIElement?) {
            guard let el else { return }
            if !focusedRoots.contains(where: { CFEqual($0, el) }) { focusedRoots.append(el) }
        }
        // system-wide focused element: climb AXParent to the containing AXMenu
        if let fe = AX.focusedElement() {
            var cur: AXUIElement? = fe
            for _ in 0..<10 {
                guard let c = cur else { break }
                let role = AX.string(c, kAXRoleAttribute) ?? ""
                if role == "AXMenu" { addRoot(c); break }
                if let parent = AX.element(c, kAXParentAttribute) {
                    cur = parent
                } else {
                    if let w = AX.element(c, kAXWindowAttribute), (AX.string(w, kAXRoleAttribute) ?? "") == "AXMenu" { addRoot(w) }
                    break
                }
            }
        }

        func walk(_ el: AXUIElement, path: [String], depth: Int) {
            if depth > 8 || out.count >= maxItems { return }
            let kids = AX.children(el)
            if kids.isEmpty { return }
            for ch in kids {
                if out.count >= maxItems { return }
                let role = AX.string(ch, kAXRoleAttribute) ?? ""
                if role == "AXMenu" { walk(ch, path: path, depth: depth + 1); continue }
                if role != "AXMenuItem" && role != "AXMenuBarItem" { continue }
                let title = cleanTitle(AX.string(ch, kAXTitleAttribute))
                let desc = cleanTitle(AX.string(ch, kAXDescriptionAttribute))
                let name = title.isEmpty ? desc : title
                let subPath = path + (name.isEmpty ? [] : [name])
                let handle = AXRegistry.shared.register(ch)
                let key = handle + "|" + name
                if !name.isEmpty && !seen.contains(key) {
                    seen.insert(key)
                    var item: [String: Any] = ["el": handle, "role": role, "title": name, "desc": desc, "menu_path": subPath]
                    if let v = rawValue(ch) { item["value"] = v }
                    if let f = AX.frame(ch) { item["frame"] = f.jsonArray }
                    if AX.bool(ch, kAXFocusedAttribute) == true { item["focused"] = true }
                    if AX.bool(ch, kAXEnabledAttribute) == false { item["enabled"] = false }
                    out.append(item)
                }
                // submenu: either an AXMenu child, or direct AXMenuItem children (some shells flatten it)
                let sub = AX.children(ch)
                if !sub.isEmpty {
                    for sm in sub {
                        let sr = AX.string(sm, kAXRoleAttribute) ?? ""
                        if sr == "AXMenu" {
                            walk(sm, path: subPath, depth: depth + 1)
                        } else if (sr == "AXMenuItem" || sr == "AXMenuBarItem") && path.count < 8 {
                            walk(ch, path: subPath, depth: depth + 1)
                            break
                        }
                    }
                }
            }
        }

        func search(_ el: AXUIElement?, depth: Int, budget: inout Int) {
            guard let el, budget > 0, depth <= 8 else { return }
            budget -= 1
            let role = AX.string(el, kAXRoleAttribute) ?? ""
            if role == "AXMenuBar" || role == "AXMenuBarItem" { return }
            if role == "AXMenu" { walk(el, path: [], depth: 0); return }
            let kids = AX.children(el)
            if kids.isEmpty { return }
            for k in kids.prefix(60) {
                if budget <= 0 { break }
                search(k, depth: depth + 1, budget: &budget)
            }
        }

        let app = AX.app(pid)
        var b1 = 320
        for k in AX.children(app).prefix(40) {
            if b1 <= 0 { break }
            search(k, depth: 0, budget: &b1)
        }
        var b2 = 80
        search(AX.element(app, kAXFocusedWindowAttribute), depth: 0, budget: &b2)
        var b3 = 80
        search(AX.element(app, kAXFocusedUIElementAttribute), depth: 0, budget: &b3)
        var b4 = 120
        for r in extraRoots {
            if b4 <= 0 { break }
            search(r, depth: 0, budget: &b4)
        }
        for r in focusedRoots { walk(r, path: [], depth: 0) }
        return Array(out.prefix(maxItems))
    }

    /// Entry point for `see.ax_elements`. `target`: {el} (that element's app), {win} (that window) or nil
    /// (the frontmost app's focused window).
    static func dump(target: Target?, maxNodes: Int = 700, maxDepth: Int = 18) -> [String: Any] {
        var pid: pid_t = 0
        var targetWindow: AXUIElement?
        if let t = target {
            switch t {
            case .element(let h):
                if let el = AXRegistry.shared.get(h) {
                    pid = AX.pid(el)
                    targetWindow = AX.window(of: el)
                }
            case .window(let id):
                if let info = Windows.info(id) { pid = info.pid; targetWindow = Windows.axWindow(id) }
            default: break
            }
        }
        if pid == 0, let app = NSWorkspace.shared.frontmostApplication { pid = app.processIdentifier }
        if pid == 0, let fa = AX.focusedApp() { pid = AX.pid(fa) }
        guard pid > 0 else {
            return ["app": "", "bundle": "", "pid": 0, "ax": AX.trusted, "error": "no front app",
                    "window_title": "", "windows": [], "menus": []]
        }
        var appPid = pid
        var appEl = AX.app(appPid)
        var wins = AX.windows(pid: appPid)
        if target == nil, wins.isEmpty, let top = Windows.list(titles: false).first, top.pid != appPid {
            // The frontmost "application" can have no window at all (notification panels, Spotlight, system
            // agents). Fall back to the owner of the topmost on-screen normal window (WindowServer order).
            appPid = top.pid
            appEl = AX.app(appPid)
            wins = AX.windows(pid: appPid)
        }
        let running = NSRunningApplication(processIdentifier: appPid)
        var out: [String: Any] = ["app": running?.localizedName ?? "", "bundle": running?.bundleIdentifier ?? "",
                                  "pid": Int(appPid), "ax": AX.trusted, "window_title": "", "windows": [], "menus": []]
        guard let focused = targetWindow ?? AX.element(appEl, kAXFocusedWindowAttribute) ?? wins.first else {
            out["no_window"] = true
            return out
        }
        out["window_title"] = AX.string(focused, kAXTitleAttribute) ?? ""
        let extra = roots(app: appEl, focused: focused, wins: wins)
        var budget = maxNodes
        var winOut: [[String: Any]] = []
        for r in extra + [Root(el: focused, frame: AX.frame(focused), prefix: "", aux: false,
                               title: AX.string(focused, kAXTitleAttribute) ?? "")] {
            if budget <= 0 { break }
            let n = node(r.el, maxDepth: maxDepth, depth: 0, budget: &budget)
            var w: [String: Any] = ["aux": r.aux, "secondary": !r.aux && !r.prefix.isEmpty, "prefix": r.prefix,
                                    "title": r.title, "nodes": [n]]
            if let f = r.frame { w["frame"] = f.jsonArray }
            winOut.append(w)
        }
        out["windows"] = winOut
        out["menus"] = menuItems(pid: appPid, extraRoots: [focused] + extra.filter { $0.aux }.map { $0.el })
        return out
    }
}
