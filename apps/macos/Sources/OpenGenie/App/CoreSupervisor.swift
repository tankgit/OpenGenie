import AppKit
import Darwin

/// All normal App builds share the same settings, discovery files and global shortcuts.
/// Never unlink the lock file: a replacement inode would admit a second owner.
enum AppInstance {
    private static var lockFD: Int32 = -1

    static func acquire() -> Bool {
        let dir = Resources.supportDir
        let fd = open(dir.appendingPathComponent("app.lock").path, O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { Log.error("cannot open app.lock (errno \(errno))"); return false }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            close(fd)
            Log.info("another OpenGenie owns app.lock; not starting another App or core")
            return false
        }
        // Releases predating app.lock still publish a PID. Don't overwrite their live bridge.
        if let data = try? Data(contentsOf: dir.appendingPathComponent("bridge.json")),
           let info = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let raw = info.int("pid"), let pid = pid_t(exactly: raw), pid > 1, pid != getpid(),
           let other = NSRunningApplication(processIdentifier: pid), !other.isTerminated,
           other.bundleIdentifier == "co.opengenie.app" {
            close(fd)
            Log.warn("another OpenGenie (pid \(pid)) owns the bridge; quit it before switching builds")
            return false
        }
        lockFD = fd  // held until process exit, including applicationWillTerminate
        return true
    }
}

/// Main-queue only. A termination callback, a pending retry and a menu restart must
/// never each launch a successor. The Process object, not a name search, owns the child.
final class CoreSupervisor {
    private var child: Process?
    private var retry: DispatchWorkItem?
    private var restarts = 0
    private var restartRequested = false
    private var stopping = false
    private var exitedSignal: DispatchSemaphore?
    private var readyAt: TimeInterval?
    private let bridge = Bridge.shared
    private let external = ProcessInfo.processInfo.environment["OPENGENIE_NO_CORE"] == "1"

    func start() {
        bridge.start(managed: !external) { [weak self] in self?.launch() }
    }

    func connected() { readyAt = ProcessInfo.processInfo.systemUptime }

    func disconnected() {
        // Settings changes may exec a new Python image with the same PID. Give it
        // time to reattach; a stuck child must not leave an empty slot forever.
        guard !stopping, !restartRequested, let child else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self, weak child] in
            guard let self, let child, child === self.child, !self.bridge.isConnected,
                  !self.stopping, !self.restartRequested, child.isRunning else { return }
            self.terminate(child)
        }
    }

    func restart() {
        guard !stopping, !external else { return }
        retry?.cancel(); retry = nil
        restarts = 0
        if let child {
            guard !restartRequested else { return }
            restartRequested = true
            terminate(child)  // even if already dead, wait for its own exit callback
        } else { launch() }
    }

    func stop() {
        stopping = true
        retry?.cancel(); retry = nil
        if let child, child.isRunning, !restartRequested { child.terminate() }
        bridge.stop()
        // AppKit is terminating; main-queue callbacks may never run again. Wait
        // only on the process-specific signal, retaining app.lock until handoff.
        if let child, let exitedSignal, exitedSignal.wait(timeout: .now() + 4) == .timedOut {
            forceIfRunning(child)
        }
        if let child, !child.isRunning { removeStaleConnector(child.processIdentifier) }
    }

    // SIGKILL skips the Core's normal Server.stop(). Never delete another owner's file.
    private func removeStaleConnector(_ pid: pid_t) {
        let url = Resources.supportDir.appendingPathComponent("connect.json")
        if let data = try? Data(contentsOf: url),
           let info = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           info.int("pid") == Int(pid) { try? FileManager.default.removeItem(at: url) }
    }

    private func terminate(_ process: Process) {
        guard process.isRunning else { return }
        process.terminate()
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self, weak process] in
            if let process { self?.forceIfRunning(process) }
        }
    }

    private func forceIfRunning(_ process: Process) {
        guard child === process, process.isRunning else { return }
        Log.warn("core \(process.processIdentifier) did not exit after SIGTERM")
        kill(process.processIdentifier, SIGKILL)
    }

    private func launch() {
        guard !stopping, !external, bridge.port != 0, child == nil, !bridge.isConnected else { return }
        guard let repo = Resources.repoDir else { Log.error("core repo not found"); return }
        let script = repo.appendingPathComponent("scripts/core.sh")
        guard FileManager.default.isExecutableFile(atPath: script.path) else { Log.warn("missing \(script.path)"); return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/zsh")
        // Keep the login PATH, but exec all the way through to Python. No intermediate shell PID.
        p.arguments = ["-lc", "exec \"$1\" run", "OpenGenie", script.path]
        p.currentDirectoryURL = repo
        var env = ProcessInfo.processInfo.environment
        env["OPENGENIE_PARENT_PID"] = String(getpid())
        env["OPENGENIE_BRIDGE_FILE"] = bridge.infoURL.path
        p.environment = env
        let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/OpenGenie/core.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        if let h = try? FileHandle(forWritingTo: logURL) { p.standardOutput = h; p.standardError = h }
        let signal = DispatchSemaphore(value: 0)
        p.terminationHandler = { [weak self] proc in
            signal.signal()
            DispatchQueue.main.async { self?.exited(proc) }
        }
        do {
            try p.run()
            child = p
            exitedSignal = signal
            bridge.expectCore(p.processIdentifier)
            Log.info("core launched: \(script.path) (pid \(p.processIdentifier), parent \(getpid()))")
        } catch { Log.error("core launch failed: \(error)") }
    }

    private func exited(_ proc: Process) {
        guard child === proc else { return }
        removeStaleConnector(proc.processIdentifier)
        child = nil
        exitedSignal = nil
        bridge.expectCore(nil)
        guard !stopping else { return }
        Log.info("core exited (pid \(proc.processIdentifier), status \(proc.terminationStatus))")
        if let readyAt, ProcessInfo.processInfo.systemUptime - readyAt > 30 { restarts = 0 }
        readyAt = nil
        if restartRequested {
            restartRequested = false
            launch()
            return
        }
        guard restarts < 5 else { Log.error("core restart limit reached; use 重启大脑 to retry"); return }
        restarts += 1
        let work = DispatchWorkItem { [weak self] in self?.launch() }
        retry = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Double(restarts) * 2, execute: work)
    }
}
