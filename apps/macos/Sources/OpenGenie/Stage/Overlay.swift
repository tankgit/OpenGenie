import AppKit
import Metal
import QuartzCore

/// Full-screen, click-through overlay for one display. GPU work happens on a private queue so a slow
/// display (or one waiting for vsync) never blocks the main thread.
final class OverlayWindow: NSWindow {
    let metalLayer = CAMetalLayer()
    let renderer: StageRenderer
    private let renderQueue: DispatchQueue
    private let lock = NSLock()
    private var inFlight = false
    private var hadContent = true

    init(screen: NSScreen) {
        let info = DisplayInfo(screen: screen)
        renderer = StageRenderer(display: info)
        renderQueue = DispatchQueue(label: "genie.render.\(Int(info.frame.minX)),\(Int(info.frame.minY))", qos: .userInteractive)
        super.init(contentRect: screen.frame, styleMask: .borderless, backing: .buffered, defer: false)
        setFrame(screen.frame, display: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        ignoresMouseEvents = true
        level = .screenSaver
        collectionBehavior = Stage.orbBehavior
        isReleasedWhenClosed = false

        metalLayer.device = GPU.shared.device
        metalLayer.pixelFormat = .bgra8Unorm
        metalLayer.isOpaque = false
        metalLayer.framebufferOnly = true
        metalLayer.maximumDrawableCount = 3
        metalLayer.allowsNextDrawableTimeout = true
        metalLayer.contentsScale = screen.backingScaleFactor
        metalLayer.drawableSize = CGSize(width: screen.frame.width * screen.backingScaleFactor,
                                         height: screen.frame.height * screen.backingScaleFactor)
        let view = NSView(frame: NSRect(origin: .zero, size: screen.frame.size))
        view.layer = metalLayer
        view.wantsLayer = true
        contentView = view
    }

    /// Called on the main thread every tick.
    func render(stage: Stage) {
        guard occlusionState.contains(.visible) else { return }
        renderer.display.ink = stage.ink
        let frame = renderer.prepare(aura: stage.aura, dust: stage.dust, time: stage.clock)
        if frame.isEmpty && !hadContent { return }
        lock.lock()
        if inFlight { lock.unlock(); return }   // previous frame still waiting for this display: skip
        inFlight = true
        lock.unlock()
        hadContent = !frame.isEmpty
        let layer = metalLayer, r = renderer
        renderQueue.async { [weak self] in
            defer { self?.lock.lock(); self?.inFlight = false; self?.lock.unlock() }
            guard let drawable = layer.nextDrawable(), let cb = GPU.shared.queue.makeCommandBuffer() else { return }
            let rp = MTLRenderPassDescriptor()
            rp.colorAttachments[0].texture = drawable.texture
            rp.colorAttachments[0].loadAction = .clear
            rp.colorAttachments[0].storeAction = .store
            rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0)
            guard let enc = cb.makeRenderCommandEncoder(descriptor: rp) else { return }
            r.encode(frame, into: enc)
            enc.endEncoding()
            cb.present(drawable)
            cb.commit()
        }
    }
}
