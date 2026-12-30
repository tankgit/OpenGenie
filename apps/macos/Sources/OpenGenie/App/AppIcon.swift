import AppKit

/// Genie's face outside the stage: the pixel orb as the app icon (Dock, About, settings) and in the menu header.
enum AppIcon {
    /// Cells of the orb (same disc as Ember) and its two open eyes.
    static let disc: [(Int, Int)] = {
        var out: [(Int, Int)] = []
        for dy in -4...4 { for dx in -4...4 where dx * dx + dy * dy <= 20 { out.append((dx, dy)) } }
        return out
    }()
    static let eyes: Set<String> = ["-2,-1", "-2,0", "2,-1", "2,0"]

    static let ion = NSColor(srgbRed: 0.486, green: 0.549, blue: 1.0, alpha: 1)
    static let orchid = NSColor(srgbRed: 0.769, green: 0.545, blue: 1.0, alpha: 1)
    static let tide = NSColor(srgbRed: 0.369, green: 0.902, blue: 0.784, alpha: 1)

    /// Draws the orb centred at `c` (flipped coordinates: y grows downward).
    static func drawOrb(center c: CGPoint, cell: CGFloat, gap: CGFloat, glow: Bool) {
        let size = cell - gap
        if glow, let ctx = NSGraphicsContext.current?.cgContext {
            let colors = [ion.withAlphaComponent(0.55).cgColor, orchid.withAlphaComponent(0.18).cgColor, NSColor.clear.cgColor] as CFArray
            if let g = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB), colors: colors, locations: [0, 0.45, 1]) {
                ctx.drawRadialGradient(g, startCenter: c, startRadius: 0, endCenter: c, endRadius: cell * 9, options: [])
            }
        }
        for (dx, dy) in disc where !eyes.contains("\(dx),\(dy)") {
            // ion at the top-left, orchid at the bottom-right, a little brighter at the rim facing the light
            let t = CGFloat(dx + dy + 8) / 16
            let col = ion.blended(withFraction: t, of: orchid) ?? ion
            let lift = max(0, CGFloat(-dx - dy) / 8) * 0.35
            col.blended(withFraction: lift, of: .white)?.setFill()
            let r = NSRect(x: c.x + CGFloat(dx) * cell - size / 2, y: c.y + CGFloat(dy) * cell - size / 2, width: size, height: size)
            NSBezierPath(roundedRect: r, xRadius: size * 0.18, yRadius: size * 0.18).fill()
        }
    }

    /// The app icon: the bundled AppIcon.icns (Genie as a ringed planet, scripts/make-icons.py),
    /// or the drawn pixel orb when running without a bundle.
    static func make() -> NSImage {
        if let url = Bundle.main.url(forResource: "AppIcon", withExtension: "icns"), let img = NSImage(contentsOf: url) { return img }
        return drawn()
    }

    static func drawn() -> NSImage {
        NSImage(size: NSSize(width: 1024, height: 1024), flipped: true) { _ in
            // macOS icon grid: 824 pt squircle centred in 1024 with a soft drop shadow.
            let body = NSRect(x: 100, y: 100, width: 824, height: 824)
            let path = NSBezierPath(roundedRect: body, xRadius: 186, yRadius: 186)
            NSGraphicsContext.saveGraphicsState()
            let sh = NSShadow(); sh.shadowColor = NSColor.black.withAlphaComponent(0.45); sh.shadowBlurRadius = 28
            sh.shadowOffset = NSSize(width: 0, height: -12); sh.set()
            NSColor(srgbRed: 0.06, green: 0.06, blue: 0.09, alpha: 1).setFill(); path.fill()
            NSGraphicsContext.restoreGraphicsState()

            NSGraphicsContext.saveGraphicsState()
            path.addClip()
            NSGradient(colors: [NSColor(srgbRed: 0.12, green: 0.12, blue: 0.17, alpha: 1),
                                NSColor(srgbRed: 0.04, green: 0.04, blue: 0.06, alpha: 1)])?.draw(in: body, angle: 90)
            drawOrb(center: CGPoint(x: 512, y: 520), cell: 50, gap: 7, glow: true)
            NSGraphicsContext.restoreGraphicsState()

            NSColor.white.withAlphaComponent(0.09).setStroke()
            let rim = NSBezierPath(roundedRect: body.insetBy(dx: 1.5, dy: 1.5), xRadius: 185, yRadius: 185)
            rim.lineWidth = 3; rim.stroke()
            return true
        }
    }

    /// The bare orb, for small places (menu header).
    static func orb(points: CGFloat) -> NSImage {
        NSImage(size: NSSize(width: points, height: points), flipped: true) { r in
            drawOrb(center: CGPoint(x: r.midX, y: r.midY), cell: points / 10, gap: points / 10 * 0.14, glow: false)
            return true
        }
    }
}

/// First row of the Genie menu: the orb, the assistant's name, and one live line about what it is doing.
final class MenuHeaderView: NSView {
    init(name: String, summary: (text: String, tone: CoreLink.Tone)) {
        super.init(frame: NSRect(x: 0, y: 0, width: 276, height: 50))
        let icon = NSImageView(frame: NSRect(x: 14, y: 9, width: 32, height: 32))
        icon.image = AppIcon.orb(points: 32)
        addSubview(icon)

        let title = NSTextField(labelWithString: name)
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        title.frame = NSRect(x: 56, y: 25, width: 206, height: 17)
        addSubview(title)

        let color: NSColor = {
            switch summary.tone {
            case .ok: return .systemGreen
            case .busy: return .systemYellow
            case .idle: return .tertiaryLabelColor
            case .bad: return .systemRed
            }
        }()
        let dot = NSView(frame: NSRect(x: 56, y: 13, width: 6, height: 6))
        dot.wantsLayer = true
        dot.layer?.cornerRadius = 3
        dot.layer?.backgroundColor = color.cgColor
        addSubview(dot)

        let line = NSTextField(labelWithString: summary.text)
        line.font = .systemFont(ofSize: 11)
        line.textColor = .secondaryLabelColor
        line.lineBreakMode = .byTruncatingTail
        line.frame = NSRect(x: 67, y: 8, width: 195, height: 15)
        addSubview(line)
    }
    required init?(coder: NSCoder) { fatalError() }
}
