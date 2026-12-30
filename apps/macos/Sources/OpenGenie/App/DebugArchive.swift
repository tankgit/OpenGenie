import Foundation
import UniformTypeIdentifiers
import ImageIO

/// The archive codec is a one-shot, stdlib-only helper, independent of the live Core.
/// The only on-disk output is the file selected in the save panel.
enum DebugArchive {
    static let maxBytes = 160 * 1024 * 1024
    enum Operation: String { case pack, unpack }
    enum Failure: LocalizedError {
        case tooLarge, unavailable, invalid, invalidImage
        var errorDescription: String? {
            switch self {
            case .tooLarge: return "调试文件超过 160 MB，无法处理。"
            case .unavailable: return "找不到调试包读写组件，请检查 App 安装。"
            case .invalid: return "调试日志格式不支持、媒体缺失或文件损坏。"
            case .invalidImage: return "截图格式无效，无法保存。"
            }
        }
    }

    static func convert(_ op: Operation, _ data: Data, repo: URL?) throws -> Data {
        guard data.count <= maxBytes else { throw Failure.tooLarge }
        guard let repo else { throw Failure.unavailable }
        let script = repo.appendingPathComponent("core/genie_core/debug_archive.py")
        let runtime = ["python/bin/python3", "core/.venv/bin/python"].map { repo.appendingPathComponent($0) }
        guard let python = runtime.first(where: { FileManager.default.isExecutableFile(atPath: $0.path) }),
              FileManager.default.isReadableFile(atPath: script.path) else { throw Failure.unavailable }
        let process = Process(), input = Pipe(), output = Pipe()
        process.executableURL = python
        process.arguments = ["-I", "-S", "-B", script.path, op.rawValue]
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        let writer = input.fileHandleForWriting
        _ = fcntl(writer.fileDescriptor, F_SETNOSIGPIPE, 1)
        try process.run()
        // Both operations consume stdin through EOF before emitting any bytes.
        do {
            try writer.write(contentsOf: data)
            try writer.close()
            let result = try output.fileHandleForReading.readToEnd()
            process.waitUntilExit()
            guard process.terminationStatus == 0, let result, !result.isEmpty else { throw Failure.invalid }
            return result
        } catch {
            try? writer.close()
            if process.isRunning { process.terminate() }
            throw Failure.invalid
        }
    }

    static func read(_ url: URL, repo: URL?) throws -> String {
        let fh = try FileHandle(forReadingFrom: url)
        defer { try? fh.close() }
        guard let data = try fh.read(upToCount: maxBytes + 1) else { throw Failure.invalid }
        guard data.count <= maxBytes else { throw Failure.tooLarge }
        let json = url.pathExtension.lowercased() == "zip" ? try convert(.unpack, data, repo: repo) : data
        guard let text = String(data: json, encoding: .utf8) else { throw Failure.invalid }
        return text
    }

    static func image(_ base64: String, mime: String) throws -> (Data, UTType) {
        let types: [String: UTType] = ["image/jpeg": .jpeg, "image/png": .png, "image/webp": .webP]
        guard let type = types[mime], let data = Data(base64Encoded: base64),
              let source = CGImageSourceCreateWithData(data as CFData, nil),
              CGImageSourceGetType(source) as String? == type.identifier,
              CGImageSourceGetCount(source) > 0 else { throw Failure.invalidImage }
        return (data, type)
    }
}
