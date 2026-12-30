import AppKit
import ScreenCaptureKit
import Vision

/// Screenshots for the Brain (ScreenCaptureKit; Genie's own windows are always excluded).
enum Capture {
    struct Shot { var jpeg: Data; var png: Data; var rect: CGRect; var pixelSize: CGSize }

    static var permitted: Bool { CGPreflightScreenCaptureAccess() }

    /// Capture a region of the screen in global points. `maxDim` bounds the longer pixel side.
    static func region(_ rect: CGRect, maxDim: CGFloat = 1600, quality: CGFloat = 0.78, fixed: CGSize? = nil,
                       includeSelf: Bool = false, showCursor: Bool = true) async throws -> Shot {
        let (image, clipped) = try await image(rect, maxDim: maxDim, fixed: fixed, includeSelf: includeSelf, showCursor: showCursor)
        let rep = NSBitmapImageRep(cgImage: image)
        guard let jpeg = rep.representation(using: .jpeg, properties: [.compressionFactor: quality]),
              let png = rep.representation(using: .png, properties: [:]) else { throw err("encode failed") }
        return Shot(jpeg: jpeg, png: png, rect: clipped, pixelSize: CGSize(width: image.width, height: image.height))
    }

    /// `fixed`: always produce exactly this pixel size (letterboxed), e.g. for a video stream whose frame size may not change.
    static func image(_ rect: CGRect, maxDim: CGFloat = 1600, fixed: CGSize? = nil, includeSelf: Bool = false,
                      showCursor: Bool = true) async throws -> (CGImage, CGRect) {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let center = rect.center
        guard let display = content.displays.first(where: { CGDisplayBounds($0.displayID).contains(center) })
                ?? content.displays.first else { throw err("no display") }
        let dframe = CGDisplayBounds(display.displayID)
        let clipped = rect.intersection(dframe)
        guard !clipped.isNull, clipped.width >= 2, clipped.height >= 2 else { throw err("region off-screen") }
        let own = includeSelf ? [] : content.applications.filter { $0.processID == ProcessInfo.processInfo.processIdentifier }
        let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
        let cfg = SCStreamConfiguration()
        cfg.sourceRect = CGRect(x: clipped.minX - dframe.minX, y: clipped.minY - dframe.minY,
                                width: clipped.width, height: clipped.height)
        let scale = (NSScreen.screens.first { Geo.toCG($0.frame).contains(center) }?.backingScaleFactor) ?? 2
        var w = clipped.width * scale, h = clipped.height * scale
        let k = min(1, maxDim / max(w, h))
        w = (w * k).rounded(); h = (h * k).rounded()
        cfg.width = Int(w); cfg.height = Int(h)
        if let f = fixed {
            cfg.width = Int(f.width); cfg.height = Int(f.height)
            cfg.preservesAspectRatio = true
            cfg.scalesToFit = true
        }
        cfg.showsCursor = showCursor
        cfg.capturesAudio = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
        return (image, clipped)
    }

    /// On-device OCR (Vision) of a screen region; boxes are returned in global points.
    static func ocr(_ rect: CGRect) async throws -> [[String: Any]] {
        let (image, clipped) = try await image(rect, maxDim: 2400)
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.recognitionLanguages = ["zh-Hans", "en-US"]
        req.usesLanguageCorrection = true
        try VNImageRequestHandler(cgImage: image, options: [:]).perform([req])
        let obs = req.results ?? []
        return obs.compactMap { o -> [String: Any]? in
            guard let c = o.topCandidates(1).first else { return nil }
            let b = o.boundingBox   // normalized, origin bottom-left
            let r = CGRect(x: clipped.minX + b.minX * clipped.width, y: clipped.minY + (1 - b.maxY) * clipped.height,
                           width: b.width * clipped.width, height: b.height * clipped.height)
            return ["text": c.string, "rect": r.jsonArray, "conf": Double(c.confidence)]
        }.sorted { a, b in
            let ra = CGRect(json: a["rect"])!, rb = CGRect(json: b["rect"])!
            return abs(ra.minY - rb.minY) > 6 ? ra.minY < rb.minY : ra.minX < rb.minX
        }
    }

    static func display(containing p: CGPoint, maxDim: CGFloat = 1600) async throws -> Shot {
        guard let s = Geo.screen(containing: p) else { throw err("no screen") }
        return try await region(Geo.toCG(s.frame), maxDim: maxDim)
    }

    /// Capture one independent visible window without including the rest of its display.
    /// The caller gets the window frame in the same global coordinate convention as AX.
    static func window(_ id: CGWindowID, maxDim: CGFloat = 2400) async throws -> Shot {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let window = content.windows.first(where: { $0.windowID == id && $0.isOnScreen }) else {
            throw err("window not found or off-screen")
        }
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let cfg = SCStreamConfiguration()
        let frame = window.frame
        let scale = max(CGFloat(filter.pointPixelScale), 1)
        var w = frame.width * scale, h = frame.height * scale
        let k = min(1, maxDim / max(w, h))
        w = (w * k).rounded(); h = (h * k).rounded()
        cfg.width = max(2, Int(w)); cfg.height = max(2, Int(h))
        cfg.showsCursor = false
        cfg.capturesAudio = false
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
        let rep = NSBitmapImageRep(cgImage: image)
        guard let data = rep.representation(using: .png, properties: [:]) else { throw err("encode failed") }
        return Shot(jpeg: data, png: data, rect: frame, pixelSize: CGSize(width: image.width, height: image.height))
    }

    private static func err(_ s: String) -> NSError { NSError(domain: "Capture", code: 1, userInfo: [NSLocalizedDescriptionKey: s]) }
}
