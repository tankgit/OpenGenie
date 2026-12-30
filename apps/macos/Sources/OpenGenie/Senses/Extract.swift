import AppKit
import PDFKit
import UniformTypeIdentifiers
import Vision

/// Text out of a file for the info library's search (docs/07 · 信息库), all on this Mac: OCR (Vision) for images,
/// PDFKit for PDFs, AppKit's readers for Word / RTF / HTML. Plain-text files genie-core reads itself.
enum Extract {
    static let limit = 60_000

    static func text(_ path: String) throws -> [String: Any] {
        let url = URL(fileURLWithPath: path)
        guard FileManager.default.isReadableFile(atPath: path) else { throw HandsError.bad("读不到这个文件") }
        let ext = url.pathExtension.lowercased()
        if let t = UTType(filenameExtension: ext), t.conforms(to: .image) {
            guard let img = NSImage(contentsOf: url), let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
                return ["text": "", "kind": "image"]
            }
            return ["text": try ocr(cg), "kind": "image", "width": cg.width, "height": cg.height]
        }
        if ext == "pdf", let doc = PDFDocument(url: url) {
            var text = doc.string ?? ""
            // a scanned PDF has no text layer: read the first pages by OCR instead
            if text.trimmingCharacters(in: .whitespacesAndNewlines).count < 20 {
                var pages: [String] = []
                for i in 0..<min(doc.pageCount, 5) {
                    guard let page = doc.page(at: i) else { continue }
                    let box = page.bounds(for: .mediaBox)
                    let scale = 2000 / max(box.width, box.height, 1)
                    let thumb = page.thumbnail(of: CGSize(width: box.width * scale, height: box.height * scale), for: .mediaBox)
                    if let cg = thumb.cgImage(forProposedRect: nil, context: nil, hints: nil) { pages.append(try ocr(cg)) }
                }
                text = pages.joined(separator: "\n\n")
            }
            return ["text": String(text.prefix(limit)), "kind": "pdf", "pages": doc.pageCount]
        }
        let docs: Set<String> = ["doc", "docx", "rtf", "rtfd", "odt", "html", "htm", "webarchive", "wordml"]
        if docs.contains(ext), let a = try? NSAttributedString(url: url, options: [:], documentAttributes: nil) {
            return ["text": String(a.string.prefix(limit)), "kind": "doc"]
        }
        return ["text": "", "kind": "other"]
    }

    static func ocr(_ image: CGImage) throws -> String {
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.recognitionLanguages = ["zh-Hans", "en-US"]
        req.usesLanguageCorrection = true
        try VNImageRequestHandler(cgImage: flattened(image), options: [:]).perform([req])
        let lines = (req.results ?? []).compactMap { o -> (String, CGRect)? in
            guard let c = o.topCandidates(1).first else { return nil }
            return (c.string, o.boundingBox)
        }.sorted { a, b in abs(a.1.maxY - b.1.maxY) > 0.01 ? a.1.maxY > b.1.maxY : a.1.minX < b.1.minX }
        return String(lines.map(\.0).joined(separator: "\n").prefix(limit))
    }

    /// Transparent images (exported diagrams, rendered PDF pages) go onto white first: dark text on "nothing" reads as
    /// dark on black otherwise. Small images are scaled up so their text is big enough to recognise.
    private static func flattened(_ image: CGImage) -> CGImage {
        let alpha = image.alphaInfo
        let opaque = alpha == .none || alpha == .noneSkipLast || alpha == .noneSkipFirst
        let scale: CGFloat = max(image.width, image.height) < 1200 ? 2 : 1
        if opaque && scale == 1 { return image }
        let w = Int(CGFloat(image.width) * scale), h = Int(CGFloat(image.height) * scale)
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return image }
        ctx.setFillColor(CGColor(gray: 1, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
        ctx.interpolationQuality = .high
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        return ctx.makeImage() ?? image
    }
}
