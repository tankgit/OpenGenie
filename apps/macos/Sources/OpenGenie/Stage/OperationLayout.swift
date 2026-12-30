import Foundation

/// Visible content only. The web panel's large transparent feather does not block a target.
enum OperationLayout {
    static func caption(orb: CGPoint, size: CGSize, visible: CGRect, beside: Bool = false) -> CGRect {
        let bounds = visible.insetBy(dx: 16, dy: 12)
        if beside {
            let x = orb.x < visible.midX ? orb.x + 48 : orb.x - 48 - size.width
            return CGRect(x: max(bounds.minX, min(x, bounds.maxX - size.width)),
                          y: max(bounds.minY, min(orb.y - size.height / 2, bounds.maxY - size.height)),
                          width: size.width, height: size.height)
        }
        let top = orb.y + 48
        let y = top + size.height <= bounds.maxY ? top : orb.y - 48 - size.height
        return CGRect(x: max(bounds.minX, min(orb.x - size.width / 2, bounds.maxX - size.width)),
                      y: max(bounds.minY, min(y, bounds.maxY - size.height)), width: size.width, height: size.height)
    }

    /// Clip the drag segment to a box, not the entire bounding rectangle of a diagonal.
    private static func crosses(_ box: CGRect, from: CGPoint, to tip: CGPoint) -> Bool {
        var lo: CGFloat = 0, hi: CGFloat = 1
        for (a, b, minV, maxV) in [(from.x, tip.x, box.minX, box.maxX), (from.y, tip.y, box.minY, box.maxY)] {
            if abs(b - a) < 0.001 {
                if a < minV || a > maxV { return false }
            } else {
                let s = (minV - a) / (b - a), t = (maxV - a) / (b - a)
                lo = max(lo, min(s, t)); hi = min(hi, max(s, t))
                if lo > hi { return false }
            }
        }
        return true
    }

    /// A point may have a zero-size AX rectangle. `from` is a drag origin, never a click offset.
    struct Action {
        let rect: CGRect
        let point: CGPoint
        let from: CGPoint?

        init(_ rect: CGRect, at point: CGPoint? = nil, from: CGPoint? = nil) {
            self.rect = rect
            self.point = point ?? rect.center
            self.from = from
        }

        func blocks(_ box: CGRect) -> Bool {
            guard let from else { return box.distance(to: point) < 24 }
            // Hands.glide uses a quadratic arc with at most 0.13 * length control-point
            // offset. Its maximum deviation from the segment is half that offset.
            let margin = 24 + 0.065 * from.distance(to: point)
            return crosses(box.insetBy(dx: -margin, dy: -margin), from: from, to: point)
        }
    }

    struct Seat: Equatable {
        var center: CGPoint
        var beside = false
    }

    /// Search only the orb's own display. First clear the input path, then get
    /// outside the window. If neither layout fits, tuck into a compact corner.
    static func park(current: Seat, visible: CGRect, size: CGSize, window: CGRect?, action: Action?) -> Seat {
        let bounds = visible.insetBy(dx: 50, dy: 50)
        guard !bounds.isEmpty else { return current }
        let work = window?.intersection(visible) ?? .null
        let control = action?.rect.intersection(visible) ?? .null
        // A large AX container is a workspace, not an indivisible button.
        let smallControl = !control.isEmpty && control.area < visible.area * 0.25
        let area = work.isEmpty && !smallControl ? control : work
        func cost(_ seat: Seat) -> CGFloat {
            let p = seat.center
            let face = CGRect(x: p.x - 46, y: p.y - 48, width: 92, height: 96)
            let text = caption(orb: p, size: size, visible: visible, beside: seat.beside)
            if seat.beside && face.intersects(text) { return .infinity }
            let words = text.insetBy(dx: -12, dy: -10)
            var score: CGFloat = 0
            if let action {
                if action.blocks(face) { score += 100_000 }
                if action.blocks(words) { score += 10_000 }
                if smallControl && (face.intersects(control) || words.intersects(control)) { score += 1_000 }
            }
            guard !area.isEmpty else { return score }
            let body = face.intersection(visible)
            let bodyOverlap = body.intersection(area).area / max(1, body.area)
            let textOverlap = words.intersection(area).area / words.area
            guard bodyOverlap + textOverlap > 0 else { return score }
            // Prefer the bottom corners over title bars. The distance bonus is
            // local so consecutive actions far from this corner don't cause jitter.
            let edge = min(abs(p.x - bounds.minX), abs(p.x - bounds.maxX))
                     + min(abs(p.y - bounds.minY), abs(p.y - bounds.maxY))
            score += 100 + 30 * bodyOverlap + 20 * textOverlap + min(15, edge / 10)
            if !seat.beside { score += 4 }
            if p.y < bounds.midY { score += 3 }
            if let action {
                let distance = min(face.distance(to: action.point), words.distance(to: action.point))
                score += max(0, 8 - distance / 36)
            }
            return score
        }

        var best = current, score = cost(current)
        guard score > 0 else { return current }
        var xs = [bounds.minX, bounds.maxX, current.center.x, bounds.midX]
        var ys = [bounds.maxY, bounds.minY, current.center.y, bounds.midY]
        let dx = max(58, size.width / 2 + 28)
        for r in [area, control] where !r.isEmpty {
            xs += [r.minX - dx, r.maxX + dx]
            ys += [r.minY - size.height - 72, r.maxY + 60]
        }
        if let point = action?.point {
            xs += [point.x - dx - 32, point.x + dx + 32]
            ys += [point.y - size.height - 96, point.y + 84]
        }
        for x in xs {
            for y in ys {
                let p = CGPoint(x: max(bounds.minX, min(x, bounds.maxX)), y: max(bounds.minY, min(y, bounds.maxY)))
                for beside in [current.beside, !current.beside] {
                    let seat = Seat(center: p, beside: beside)
                    // A fixed relocation cost keeps the seat stable on small frame changes.
                    let candidate = cost(seat) + 1 + current.center.distance(to: p) / max(visible.width, visible.height)
                    if candidate < score { best = seat; score = candidate }
                }
            }
        }
        return best
    }

    /// Classic: prefer staying put, then a short sidestep around the preview.
    static func position(current: CGPoint, visible: CGRect, size: CGSize, target: CGRect,
                         from: CGPoint? = nil) -> CGPoint {
        let tip = CGPoint(x: target.midX, y: target.midY)
        if target.area > visible.area * 0.72 {
            let corner = CGPoint(x: visible.maxX - 56, y: visible.minY + 56)
            if current.distance(to: corner) > 8 { return corner }
            return current
        }
        func obstructs(_ box: CGRect) -> Bool {
            if box.intersects(target) { return true }
            guard let from else { return false }
            return crosses(box, from: from, to: tip)
        }
        func cost(_ p: CGPoint) -> CGFloat {
            let face = CGRect(x: p.x - 48, y: p.y - 48, width: 96, height: 96)
            let words = caption(orb: p, size: size, visible: visible).insetBy(dx: -38, dy: -28)
            return (obstructs(face) ? 1_000_000 : 0) + (obstructs(words) ? 100_000 : 0)
        }
        guard cost(current) > 0 else { return current }
        let bounds = visible.insetBy(dx: 36, dy: 36)
        let dx = max(112, size.width / 2 + 56)
        let xs = [current.x, target.minX - dx, target.maxX + dx, bounds.minX, bounds.maxX, bounds.midX]
        let ys = [current.y, target.maxY + 64, target.minY - size.height - 98, bounds.minY, bounds.maxY]
        var best = current, score = cost(current)
        for x in xs {
            for y in ys {
                let p = CGPoint(x: max(bounds.minX, min(x, bounds.maxX)), y: max(bounds.minY, min(y, bounds.maxY)))
                let candidate = cost(p) + hypot(current.x - p.x, current.y - p.y)
                if candidate < score { best = p; score = candidate }
            }
        }
        return best
    }
}
