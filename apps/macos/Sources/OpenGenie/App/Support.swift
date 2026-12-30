import AppKit

// MARK: - Logging

enum Log {
    private static let queue = DispatchQueue(label: "genie.log")
    private static let observerLock = NSLock()
    private static var observer: ((String, String, Date) -> Void)?
    private static let fileURL: URL = {
        let dir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/OpenGenie")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("app.log")
    }()
    private static let formatter: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "HH:mm:ss.SSS"; return f
    }()

    static func info(_ msg: @autoclosure () -> String) { write("INFO", msg()) }
    static func warn(_ msg: @autoclosure () -> String) { write("WARN", msg()) }
    static func error(_ msg: @autoclosure () -> String) { write("ERROR", msg()) }

    /// The debug window subscribes only while it is open; console/file logging is unchanged.
    static func setObserver(_ callback: ((String, String, Date) -> Void)?) {
        observerLock.lock()
        observer = callback
        observerLock.unlock()
    }

    private static func write(_ level: String, _ msg: String) {
        let now = Date()
        let line = "\(formatter.string(from: now)) [\(level)] \(msg)\n"
        FileHandle.standardError.write(line.data(using: .utf8)!)
        queue.async {
            if let h = try? FileHandle(forWritingTo: fileURL) {
                h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); try? h.close()
            } else {
                try? line.data(using: .utf8)!.write(to: fileURL)
            }
        }
        observerLock.lock()
        let callback = observer
        observerLock.unlock()
        callback?(level, msg, now)
    }
}

// MARK: - Geometry
// Global convention: screen points, origin at top-left of the primary display, y grows downward
// (same as AX / CGEvent / CGWindowList). AppKit (bottom-left) is only used to place windows.

enum Geo {
    static var primaryHeight: CGFloat { NSScreen.screens.first?.frame.height ?? 0 }

    static func toAppKit(_ r: CGRect) -> NSRect {
        NSRect(x: r.minX, y: primaryHeight - r.maxY, width: r.width, height: r.height)
    }
    static func toCG(_ r: NSRect) -> CGRect {
        CGRect(x: r.minX, y: primaryHeight - r.maxY, width: r.width, height: r.height)
    }
    static func toCG(point p: NSPoint) -> CGPoint { CGPoint(x: p.x, y: primaryHeight - p.y) }
    static func mouse() -> CGPoint { toCG(point: NSEvent.mouseLocation) }

    static func screen(containing p: CGPoint) -> NSScreen? {
        NSScreen.screens.first { toCG($0.frame).contains(p) } ?? nearestScreen(to: p)
    }
    static func nearestScreen(to p: CGPoint) -> NSScreen? {
        NSScreen.screens.min { toCG($0.frame).distance(to: p) < toCG($1.frame).distance(to: p) }
    }
    static func screen(for r: CGRect) -> NSScreen? {
        NSScreen.screens.max { toCG($0.frame).intersection(r).area < toCG($1.frame).intersection(r).area }
            .flatMap { toCG($0.frame).intersects(r) ? $0 : nil } ?? screen(containing: r.center)
    }
    /// Visible area (without menu bar and Dock) in global CG coordinates.
    static func visibleFrame(of s: NSScreen) -> CGRect { toCG(s.visibleFrame) }

    static func snap(_ v: CGFloat, _ grid: CGFloat = 6) -> CGFloat { (v / grid).rounded() * grid }
    static func snap(_ p: CGPoint, _ grid: CGFloat = 6) -> CGPoint { CGPoint(x: snap(p.x, grid), y: snap(p.y, grid)) }

    /// Nearest point on the border of `rect` from `p` (p may be inside).
    static func nearestEdgePoint(of rect: CGRect, from p: CGPoint) -> CGPoint {
        let dl = abs(p.x - rect.minX), dr = abs(rect.maxX - p.x)
        let dt = abs(p.y - rect.minY), db = abs(rect.maxY - p.y)
        let m = min(dl, dr, dt, db)
        let cx = min(max(p.x, rect.minX), rect.maxX), cy = min(max(p.y, rect.minY), rect.maxY)
        if m == dl { return CGPoint(x: rect.minX, y: cy) }
        if m == dr { return CGPoint(x: rect.maxX, y: cy) }
        if m == dt { return CGPoint(x: cx, y: rect.minY) }
        return CGPoint(x: cx, y: rect.maxY)
    }
}

extension CGRect {
    var center: CGPoint { CGPoint(x: midX, y: midY) }
    var area: CGFloat { isNull ? 0 : width * height }
    func distance(to p: CGPoint) -> CGFloat {
        let dx = max(minX - p.x, 0, p.x - maxX), dy = max(minY - p.y, 0, p.y - maxY)
        return (dx * dx + dy * dy).squareRoot()
    }
    var jsonArray: [Double] { [Double(minX), Double(minY), Double(width), Double(height)] }
    init?(json: Any?) {
        guard let a = json as? [Any], a.count == 4 else { return nil }
        let v = a.compactMap { ($0 as? NSNumber)?.doubleValue }
        guard v.count == 4 else { return nil }
        self.init(x: v[0], y: v[1], width: v[2], height: v[3])
    }
}

extension CGPoint {
    func distance(to p: CGPoint) -> CGFloat { hypot(x - p.x, y - p.y) }
    static func + (a: CGPoint, b: CGPoint) -> CGPoint { CGPoint(x: a.x + b.x, y: a.y + b.y) }
    static func - (a: CGPoint, b: CGPoint) -> CGPoint { CGPoint(x: a.x - b.x, y: a.y - b.y) }
    static func * (a: CGPoint, k: CGFloat) -> CGPoint { CGPoint(x: a.x * k, y: a.y * k) }
    var length: CGFloat { hypot(x, y) }
    var jsonArray: [Double] { [Double(x), Double(y)] }
    init?(json: Any?) {
        guard let a = json as? [Any], a.count == 2,
              let x = (a[0] as? NSNumber)?.doubleValue, let y = (a[1] as? NSNumber)?.doubleValue else { return nil }
        self.init(x: x, y: y)
    }
}

// MARK: - Easing

enum Ease {
    /// cubic-bezier(0.16, 1, 0.3, 1) approximation ("emerge")
    static func emerge(_ t: CGFloat) -> CGFloat { let u = min(max(t, 0), 1); return 1 - pow(1 - u, 3.4) }
    static func inOut(_ t: CGFloat) -> CGFloat { let u = min(max(t, 0), 1); return u < 0.5 ? 4 * u * u * u : 1 - pow(-2 * u + 2, 3) / 2 }
    static func recede(_ t: CGFloat) -> CGFloat { let u = min(max(t, 0), 1); return u * u * u }
}

// MARK: - Misc

func onMain(_ block: @escaping () -> Void) {
    if Thread.isMainThread { block() } else { DispatchQueue.main.async(execute: block) }
}

func onMainSync<T>(_ block: () -> T) -> T {
    if Thread.isMainThread { return block() }
    return DispatchQueue.main.sync(execute: block)
}

/// Repository / resource lookup for the bundled web UI.
enum Resources {
    static var webDir: URL {
        if let r = Bundle.main.resourceURL?.appendingPathComponent("web"),
           FileManager.default.fileExists(atPath: r.appendingPathComponent("glass.html").path) { return r }
        if let env = ProcessInfo.processInfo.environment["OPENGENIE_WEB_DIR"] { return URL(fileURLWithPath: env) }
        // Dev fallback: <repo>/apps/macos/web relative to this source file.
        let src = URL(fileURLWithPath: #filePath)
        return src.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("web")
    }
    static var repoDir: URL? {
        if let s = Bundle.main.object(forInfoDictionaryKey: "OpenGenieRepo") as? String { return URL(fileURLWithPath: s) }
        if let env = ProcessInfo.processInfo.environment["OPENGENIE_REPO"] { return URL(fileURLWithPath: env) }
        // Release builds carry core, prompts and a Python runtime in Resources/genie (scripts/package.sh).
        if let b = Bundle.main.resourceURL?.appendingPathComponent("genie"),
           FileManager.default.fileExists(atPath: b.appendingPathComponent("core").path) { return b }
        let src = URL(fileURLWithPath: #filePath)
        let repo = src.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        return FileManager.default.fileExists(atPath: repo.appendingPathComponent("core").path) ? repo : nil
    }
    static var supportDir: URL {
        let d = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/OpenGenie")
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }
}

extension Dictionary where Key == String, Value == Any {
    func str(_ k: String) -> String? { self[k] as? String }
    func num(_ k: String) -> Double? { (self[k] as? NSNumber)?.doubleValue }
    func int(_ k: String) -> Int? { (self[k] as? NSNumber)?.intValue }
    func bool(_ k: String) -> Bool? { (self[k] as? NSNumber)?.boolValue }
    func dict(_ k: String) -> [String: Any]? { self[k] as? [String: Any] }
}
