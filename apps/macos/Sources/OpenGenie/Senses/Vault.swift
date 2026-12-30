import AppKit
import LocalAuthentication
import Security

/// 密钥库 (docs/07 · 信息库): passwords, API keys and other secrets. The values live in the login Keychain (service
/// `co.opengenie.vault`), never in genie-core's files; the info library only keeps a name and a note for each.
///
/// Every read is gated by the user, every time: Touch ID (or the Mac's password) through LocalAuthentication, with the
/// reason saying who wants it ("Genie 想用「OpenAI Key」：给 Cursor 填 API Key"). A fresh LAContext per request, so
/// nothing is remembered between reads. Writing and deleting need no unlock; deleting asks too.
enum Vault {
    static let service = "co.opengenie.vault"

    enum Failure: Error {
        case cancelled, unavailable(String), notFound, keychain(OSStatus)
        var hands: HandsError {
            switch self {
            case .cancelled: return HandsError(code: "denied", message: "用户没有通过验证（取消了或验证失败）")
            case .unavailable(let m): return HandsError(code: "unavailable", message: "这台 Mac 现在没法验证身份：\(m)")
            case .notFound: return HandsError(code: "not_found", message: "密钥库里没有这一条（可能已被删除）")
            case .keychain(let s): return HandsError(code: "keychain", message: "钥匙串出错（\(s)）：\(SecCopyErrorMessageString(s, nil) as String? ?? "")")
            }
        }
    }

    // MARK: Keychain

    /// The login keychain (a Developer ID app can't use the data-protection one without a provisioning profile). Items
    /// are never synchronizable (no iCloud), and the keychain's own access list lets only OpenGenie read them without
    /// a system prompt; on top of that, every read here asks the user (Touch ID / password).
    private static func base(_ id: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
         kSecAttrAccount as String: id, kSecAttrSynchronizable as String: false]
    }

    static func store(_ id: String, value: String, label: String) throws {
        let data = Data(value.utf8)
        let base = base(id)
        let attrs: [String: Any] = [kSecValueData as String: data, kSecAttrLabel as String: "OpenGenie · \(label)",
                                    kSecAttrDescription as String: "OpenGenie 密钥库"]
        var st = SecItemUpdate(base as CFDictionary, attrs as CFDictionary)
        if st == errSecItemNotFound { st = SecItemAdd(base.merging(attrs) { a, _ in a } as CFDictionary, nil) }
        guard st == errSecSuccess else { throw Failure.keychain(st) }
    }

    private static func load(_ id: String) throws -> String {
        var q = base(id)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        let st = SecItemCopyMatching(q as CFDictionary, &out)
        if st == errSecItemNotFound { throw Failure.notFound }
        guard st == errSecSuccess, let d = out as? Data, let s = String(data: d, encoding: .utf8) else { throw Failure.keychain(st) }
        return s
    }

    static func delete(_ id: String) throws {
        let st = SecItemDelete(base(id) as CFDictionary)
        guard st == errSecSuccess || st == errSecItemNotFound else { throw Failure.keychain(st) }
    }

    static func exists(_ id: String) -> Bool {
        return SecItemCopyMatching(base(id) as CFDictionary, nil) == errSecSuccess
    }

    // MARK: App secrets (no unlock)

    /// Credentials genie-core itself needs every time it starts — the Feishu bot's App Secret (docs/10). Same login
    /// keychain, own service, never synchronizable; only OpenGenie can read them without a system prompt, and they
    /// are not shown in 密钥库 (no Touch ID: Genie needs them unattended).
    static let appService = "co.opengenie.secrets"

    private static func appBase(_ name: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: appService,
         kSecAttrAccount as String: name, kSecAttrSynchronizable as String: false]
    }

    static func setAppSecret(_ name: String, _ value: String) throws {
        let base = appBase(name)
        let attrs: [String: Any] = [kSecValueData as String: Data(value.utf8), kSecAttrLabel as String: "OpenGenie · \(name)",
                                    kSecAttrDescription as String: "OpenGenie 连接用的凭证"]
        var st = SecItemUpdate(base as CFDictionary, attrs as CFDictionary)
        if st == errSecItemNotFound { st = SecItemAdd(base.merging(attrs) { a, _ in a } as CFDictionary, nil) }
        guard st == errSecSuccess else { throw Failure.keychain(st) }
    }

    static func appSecret(_ name: String) throws -> String? {
        var q = appBase(name)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        let st = SecItemCopyMatching(q as CFDictionary, &out)
        if st == errSecItemNotFound { return nil }
        guard st == errSecSuccess, let d = out as? Data else { throw Failure.keychain(st) }
        return String(data: d, encoding: .utf8)
    }

    static func deleteAppSecret(_ name: String) throws {
        let st = SecItemDelete(appBase(name) as CFDictionary)
        guard st == errSecSuccess || st == errSecItemNotFound else { throw Failure.keychain(st) }
    }

    // MARK: Asking the user

    /// What this Mac can use to confirm it's the user: "Touch ID", "Apple Watch", "密码" (always available when a login
    /// password is set), or nil when nothing is.
    static func method() -> String? {
        let ctx = LAContext()
        var err: NSError?
        if ctx.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &err) { return ctx.biometryType == .touchID ? "Touch ID" : "生物识别" }
        if ctx.canEvaluatePolicy(.deviceOwnerAuthenticationWithWatch, error: &err) { return "Apple Watch" }
        if ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) { return "密码" }
        return nil
    }

    /// Ask the user (Touch ID, else the Mac's password). `reason` is shown in the system dialog.
    static func confirm(_ reason: String, done: @escaping (Result<Void, Failure>) -> Void) {
        let ctx = LAContext()
        ctx.localizedCancelTitle = "不给"
        ctx.localizedFallbackTitle = "输入密码"
        ctx.touchIDAuthenticationAllowableReuseDuration = 0          // never "remembered": each read asks again
        var err: NSError?
        guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else {
            done(.failure(.unavailable(err?.localizedDescription ?? "没有可用的验证方式"))); return
        }
        NSApp.activate(ignoringOtherApps: true)   // the sheet must come to the front, even from a background agent app
        ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { ok, e in
            onMain {
                if ok { done(.success(())) }
                else if let le = e as? LAError, [.userCancel, .appCancel, .systemCancel, .authenticationFailed, .userFallback].contains(le.code) {
                    done(.failure(.cancelled))
                } else { done(.failure(.unavailable(e?.localizedDescription ?? "验证没完成"))) }
            }
        }
    }

    /// Unlock one secret: ask, then read it. One question per secret, every time.
    static func reveal(_ id: String, reason: String, done: @escaping (Result<String, Failure>) -> Void) {
        guard exists(id) else { done(.failure(.notFound)); return }
        Log.info("vault: asking to unlock \(id)")
        confirm(reason) { r in
            switch r {
            case .failure(let f): Log.info("vault: \(id) not unlocked"); done(.failure(f))
            case .success:
                do { let v = try load(id); Log.info("vault: \(id) unlocked"); done(.success(v)) }
                catch let f as Failure { done(.failure(f)) }
                catch { done(.failure(.keychain(errSecInternalError))) }
            }
        }
    }

    // MARK: Using a secret without handing it to anyone

    /// Copy to the clipboard for `seconds`, then clear it again (only if the clipboard still holds the secret).
    /// Marked as concealed/transient so clipboard managers and Universal Clipboard leave it alone.
    static func copy(_ value: String, seconds: Double = 30) {
        let pb = NSPasteboard.general
        pb.clearContents()
        let item = NSPasteboardItem()
        item.setString(value, forType: .string)
        item.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType"))
        item.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
        pb.writeObjects([item])
        let count = pb.changeCount
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) {
            if pb.changeCount == count { pb.clearContents() }
        }
    }

    /// Paste into whatever has focus (the user's own password field, a terminal, a form) — never typed key by key,
    /// never shown on screen; the clipboard is restored right after.
    static func paste(_ value: String) throws {
        let pb = NSPasteboard.general
        let saved: [NSPasteboardItem] = (pb.pasteboardItems ?? []).map { item in
            let copy = NSPasteboardItem()
            for t in item.types { if let d = item.data(forType: t) { copy.setData(d, forType: t) } }
            return copy
        }
        pb.clearContents()
        let item = NSPasteboardItem()
        item.setString(value, forType: .string)
        item.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType"))
        item.setString("", forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
        pb.writeObjects([item])
        let src = CGEventSource(stateID: .combinedSessionState)
        for down in [true, false] {
            let e = CGEvent(keyboardEventSource: src, virtualKey: 9, keyDown: down)   // v
            e?.flags = .maskCommand
            e?.post(tap: .cghidEventTap)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
            pb.clearContents()
            if !saved.isEmpty { pb.writeObjects(saved) }
        }
    }
}
