import AppKit
import Metal
import MetalKit
import simd

struct DustUniforms {
    var size: SIMD2<Float>
    var origin: SIMD2<Float>
    var time: Float
    var ink: Float = 0
}

/// Shared Metal objects.
final class GPU {
    static let shared = GPU()
    let device: MTLDevice
    let queue: MTLCommandQueue
    let auraPipeline: MTLRenderPipelineState
    let dustPipeline: MTLRenderPipelineState

    private init() {
        guard let dev = MTLCreateSystemDefaultDevice(), let q = dev.makeCommandQueue() else { fatalError("Metal unavailable") }
        device = dev; queue = q
        let lib: MTLLibrary
        do { lib = try dev.makeLibrary(source: Shaders.source, options: nil) }
        catch { fatalError("Shader compile failed: \(error)") }
        func pipeline(_ v: String, _ f: String) -> MTLRenderPipelineState {
            let d = MTLRenderPipelineDescriptor()
            d.vertexFunction = lib.makeFunction(name: v)
            d.fragmentFunction = lib.makeFunction(name: f)
            let a = d.colorAttachments[0]!
            a.pixelFormat = .bgra8Unorm
            a.isBlendingEnabled = true
            a.rgbBlendOperation = .add; a.alphaBlendOperation = .add
            a.sourceRGBBlendFactor = .one; a.sourceAlphaBlendFactor = .one
            a.destinationRGBBlendFactor = .oneMinusSourceAlpha; a.destinationAlphaBlendFactor = .oneMinusSourceAlpha
            do { return try dev.makeRenderPipelineState(descriptor: d) }
            catch { fatalError("Pipeline \(v)/\(f) failed: \(error)") }
        }
        auraPipeline = pipeline("aura_vertex", "aura_fragment")
        dustPipeline = pipeline("dust_vertex", "dust_fragment")
    }
}

/// Describes one physical display for rendering.
struct DisplayInfo {
    var frame: CGRect          // global CG coordinates (top-left origin)
    var notch: SIMD4<Float>    // x0, x1, height, radius in local points
    var cornerRadius: CGFloat
    var scale: CGFloat
    var ink: Float = 0

    init(screen: NSScreen) {
        frame = Geo.toCG(screen.frame)
        scale = screen.backingScaleFactor
        let top = screen.safeAreaInsets.top
        if top > 0, let l = screen.auxiliaryTopLeftArea, let r = screen.auxiliaryTopRightArea {
            let ox = screen.frame.minX
            let x0 = l.maxX - (l.minX >= ox - 1 && ox != 0 ? ox : 0)
            let x1 = r.minX - (r.minX >= ox - 1 && ox != 0 ? ox : 0)
            notch = SIMD4(Float(x0), Float(x1), Float(top), 9)
        } else {
            notch = .zero
        }
        let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? 0
        cornerRadius = CGDisplayIsBuiltin(id) != 0 ? 10 : 0
    }

    init(frame: CGRect, notch: SIMD4<Float> = .zero, cornerRadius: CGFloat = 10, scale: CGFloat = 2, ink: Float = 0) {
        self.frame = frame; self.notch = notch; self.cornerRadius = cornerRadius; self.scale = scale; self.ink = ink
    }
}

/// One display's frame, prepared on the main thread and encoded on a render queue.
struct StageFrame {
    var aura: AuraUniforms?
    var dust: [DustInstance]
    var dustUniforms: DustUniforms
    var isEmpty: Bool { aura == nil && dust.isEmpty }
}

/// Draws aura + dust for one display.
final class StageRenderer {
    var display: DisplayInfo
    private var stripBuffer: MTLBuffer?
    private var stripSize: CGSize = .zero

    init(display: DisplayInfo) { self.display = display }

    func prepare(aura: Aura, dust: DustField, time: Double) -> StageFrame {
        let size = display.frame.size
        let au: AuraUniforms? = aura.visible
            ? aura.uniforms(displayFrame: display.frame, notch: display.notch, cornerRadius: display.cornerRadius, time: time)
            : nil
        let du = DustUniforms(size: SIMD2(Float(size.width), Float(size.height)),
                              origin: SIMD2(Float(display.frame.minX), Float(display.frame.minY)),
                              time: Float(time.truncatingRemainder(dividingBy: 10_000)), ink: display.ink)
        return StageFrame(aura: au, dust: dust.instances(in: display.frame), dustUniforms: du)
    }

    func encode(_ frame: StageFrame, into enc: MTLRenderCommandEncoder) {
        let gpu = GPU.shared
        if var u = frame.aura {
            let strips = stripVertices(size: display.frame.size, band: 170, top: CGFloat(display.notch.z))
            enc.setRenderPipelineState(gpu.auraPipeline)
            enc.setVertexBuffer(strips, offset: 0, index: 0)
            enc.setVertexBytes(&u, length: MemoryLayout<AuraUniforms>.stride, index: 1)
            enc.setFragmentBytes(&u, length: MemoryLayout<AuraUniforms>.stride, index: 1)
            enc.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 24)
        }
        if !frame.dust.isEmpty {
            var du = frame.dustUniforms
            let len = MemoryLayout<DustInstance>.stride * frame.dust.count
            guard let buf = gpu.device.makeBuffer(bytes: frame.dust, length: len, options: .storageModeShared) else { return }
            enc.setRenderPipelineState(gpu.dustPipeline)
            enc.setVertexBuffer(buf, offset: 0, index: 0)
            enc.setVertexBytes(&du, length: MemoryLayout<DustUniforms>.stride, index: 1)
            enc.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 6, instanceCount: frame.dust.count)
        }
    }

    /// Four non-overlapping strips covering the band along the edges.
    private func stripVertices(size: CGSize, band: CGFloat, top: CGFloat) -> MTLBuffer? {
        if let b = stripBuffer, stripSize == size { return b }
        let W = Float(size.width), H = Float(size.height), B = Float(band), T = Float(band + top)
        func quad(_ x0: Float, _ y0: Float, _ x1: Float, _ y1: Float) -> [SIMD2<Float>] {
            [SIMD2(x0, y0), SIMD2(x1, y0), SIMD2(x0, y1), SIMD2(x1, y0), SIMD2(x1, y1), SIMD2(x0, y1)]
        }
        let v = quad(0, 0, W, T) + quad(0, H - B, W, H) + quad(0, T, B, H - B) + quad(W - B, T, W, H - B)
        stripBuffer = GPU.shared.device.makeBuffer(bytes: v, length: MemoryLayout<SIMD2<Float>>.stride * v.count)
        stripSize = size
        return stripBuffer
    }
}

/// Offscreen rendering used by `--render-test` to verify shaders and formations without a display.
enum OffscreenRender {
    static func render(display: DisplayInfo, aura: Aura, dust: DustField, time: Double,
                       background: (Double, Double, Double)) -> CGImage? {
        let gpu = GPU.shared
        let w = Int(display.frame.width * display.scale), h = Int(display.frame.height * display.scale)
        let td = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: w, height: h, mipmapped: false)
        td.usage = [.renderTarget, .shaderRead]
        td.storageMode = .shared
        guard let tex = gpu.device.makeTexture(descriptor: td), let cb = gpu.queue.makeCommandBuffer() else { return nil }
        let rp = MTLRenderPassDescriptor()
        rp.colorAttachments[0].texture = tex
        rp.colorAttachments[0].loadAction = .clear
        rp.colorAttachments[0].storeAction = .store
        rp.colorAttachments[0].clearColor = MTLClearColor(red: background.0, green: background.1, blue: background.2, alpha: 1)
        guard let enc = cb.makeRenderCommandEncoder(descriptor: rp) else { return nil }
        let r = StageRenderer(display: display)
        r.encode(r.prepare(aura: aura, dust: dust, time: time), into: enc)
        enc.endEncoding()
        cb.commit(); cb.waitUntilCompleted()
        var bytes = [UInt8](repeating: 0, count: w * h * 4)
        tex.getBytes(&bytes, bytesPerRow: w * 4, from: MTLRegionMake2D(0, 0, w, h), mipmapLevel: 0)
        let cs = CGColorSpaceCreateDeviceRGB()
        let info = CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        guard let ctx = CGContext(data: &bytes, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                  space: cs, bitmapInfo: info.rawValue) else { return nil }
        return ctx.makeImage()
    }
}
