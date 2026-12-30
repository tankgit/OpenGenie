import AppKit
import QuartzCore

/// "I'm reading this" (06 §4, show.scan): a sheet of soft light passes over the target once, like a reflection
/// moving across glass — no pixels. A faint veil settles on the region, a wide specular band sweeps across it
/// diagonally, and both fade away. Drawn in its own click-through panel above the windows it reads.
final class Sheen {
    static let shared = Sheen()

    private final class Run {
        let panel: NSPanel
        let host: CALayer
        var token = UUID()
        init(panel: NSPanel, host: CALayer) { self.panel = panel; self.host = host }
    }
    private var runs: [String: Run] = [:]

    /// Sweep light over `rect` (CG screen coordinates). `ttl` = how long the region stays lit (one sweep per ~1.1 s).
    func sweep(_ key: String, rect: CGRect, tint: NSColor, ttl: Double) {
        guard rect.width > 4, rect.height > 4 else { return }
        let run = runs[key] ?? make()
        runs[key] = run
        let token = UUID()
        run.token = token

        // the panel hugs the region with a little room for the glow
        let pad: CGFloat = 18
        let frame = Geo.toAppKit(rect.insetBy(dx: -pad, dy: -pad))
        run.panel.setFrame(frame, display: false)
        run.host.frame = CGRect(origin: .zero, size: frame.size)
        run.host.sublayers?.forEach { $0.removeFromSuperlayer() }
        run.panel.orderFrontRegardless()

        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        let body = CGRect(x: pad, y: pad, width: rect.width, height: rect.height)
        let radius = min(14, min(rect.width, rect.height) * 0.12)

        // 1 · the veil: a barely-there frosted tint over the region, brighter towards the top edge
        let veil = CAGradientLayer()
        veil.frame = body
        veil.cornerRadius = radius
        veil.colors = [NSColor.white.withAlphaComponent(0.10).cgColor,
                       tint.withAlphaComponent(0.05).cgColor,
                       NSColor.white.withAlphaComponent(0.03).cgColor]
        veil.locations = [0, 0.55, 1]
        veil.startPoint = CGPoint(x: 0.5, y: 1); veil.endPoint = CGPoint(x: 0.5, y: 0)
        veil.borderWidth = 1
        veil.borderColor = NSColor.white.withAlphaComponent(0.16).cgColor
        veil.shadowColor = tint.cgColor
        veil.shadowOpacity = 0.35
        veil.shadowRadius = 14
        veil.shadowOffset = .zero
        veil.opacity = 0
        run.host.addSublayer(veil)

        // 2 · the specular band, clipped to the region, travelling across it on a slant
        let clip = CALayer()
        clip.frame = body
        clip.cornerRadius = radius
        clip.masksToBounds = true
        run.host.addSublayer(clip)
        let span = hypot(body.width, body.height)
        let band = CAGradientLayer()
        let bandW = max(80, min(span * 0.42, 360))
        band.bounds = CGRect(x: 0, y: 0, width: bandW, height: span * 1.6)
        band.position = CGPoint(x: -bandW, y: body.height / 2)
        band.setAffineTransform(CGAffineTransform(rotationAngle: -.pi / 7))
        band.startPoint = CGPoint(x: 0, y: 0.5); band.endPoint = CGPoint(x: 1, y: 0.5)
        band.colors = [tint.withAlphaComponent(0).cgColor, tint.withAlphaComponent(0.05).cgColor,
                       NSColor.white.withAlphaComponent(0.11).cgColor, NSColor.white.withAlphaComponent(0.19).cgColor,
                       NSColor.white.withAlphaComponent(0.11).cgColor, tint.withAlphaComponent(0.05).cgColor,
                       tint.withAlphaComponent(0).cgColor]
        band.locations = [0, 0.18, 0.38, 0.5, 0.62, 0.82, 1]
        clip.addSublayer(band)

        // 3 · a thin bright edge riding the leading side of the band (the "glint")
        let glint = CAGradientLayer()
        glint.bounds = CGRect(x: 0, y: 0, width: 40, height: span * 1.6)
        glint.position = CGPoint(x: bandW * 0.54, y: span * 0.8)
        glint.colors = [NSColor.white.withAlphaComponent(0).cgColor, NSColor.white.withAlphaComponent(0.14).cgColor,
                        NSColor.white.withAlphaComponent(0).cgColor]
        glint.startPoint = CGPoint(x: 0, y: 0.5); glint.endPoint = CGPoint(x: 1, y: 0.5)
        band.addSublayer(glint)

        let life = max(0.9, ttl)
        let ease = CAMediaTimingFunction(controlPoints: 0.45, 0, 0.25, 1)
        if reduce {
            veil.opacity = 1
            band.opacity = 0
        } else {
            let fadeIn = CABasicAnimation(keyPath: "opacity")
            fadeIn.fromValue = 0; fadeIn.toValue = 1; fadeIn.duration = 0.28
            veil.add(fadeIn, forKey: "in")
            veil.opacity = 1
            let sweeps = max(1, Int((life / 1.1).rounded()))
            let move = CABasicAnimation(keyPath: "position.x")
            move.fromValue = -bandW
            move.toValue = body.width + bandW
            move.duration = 1.05
            move.timingFunction = ease
            move.repeatCount = Float(sweeps)
            move.beginTime = CACurrentMediaTime() + 0.08
            move.fillMode = .backwards
            band.add(move, forKey: "sweep")
            band.position.x = body.width + bandW
        }

        // let it go: the veil dims and the panel hides, unless a newer sweep took over
        DispatchQueue.main.asyncAfter(deadline: .now() + life) { [weak self] in
            guard let self, let r = self.runs[key], r.token == token else { return }
            CATransaction.begin()
            CATransaction.setAnimationDuration(0.45)
            CATransaction.setCompletionBlock { [weak self] in
                guard let self, let r = self.runs[key], r.token == token else { return }
                r.panel.orderOut(nil)
                r.host.sublayers?.forEach { $0.removeFromSuperlayer() }
            }
            veil.opacity = 0
            clip.opacity = 0
            CATransaction.commit()
        }
    }

    func clear(_ key: String? = nil) {
        let keys = key.map { [$0] } ?? Array(runs.keys)
        for k in keys {
            guard let r = runs[k] else { continue }
            r.token = UUID()
            r.panel.orderOut(nil)
            r.host.sublayers?.forEach { $0.removeFromSuperlayer() }
        }
    }

    private func make() -> Run {
        let p = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.ignoresMouseEvents = true
        p.level = .screenSaver
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        p.isReleasedWhenClosed = false
        let v = NSView(frame: .zero)
        v.wantsLayer = true
        let host = CALayer()
        v.layer?.addSublayer(host)
        p.contentView = v
        return Run(panel: p, host: host)
    }
}
