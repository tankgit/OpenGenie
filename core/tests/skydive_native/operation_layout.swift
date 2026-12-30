// Compile with App/Support.swift and Stage/OperationLayout.swift. No desktop access.
import Foundation

@main
struct OperationLayoutTest {
    typealias Seat = OperationLayout.Seat
    typealias Action = OperationLayout.Action

    static func main() {
        let visible = CGRect(x: 0, y: 38, width: 1440, height: 830)
        let size = CGSize(width: 320, height: 36)
        let notch = Seat(center: CGPoint(x: 720, y: 55))
        let middle = Seat(center: visible.center)
        let left = CGRect(x: 0, y: 38, width: 720, height: 830)
        let right = left.offsetBy(dx: 720, dy: 0)
        func park(_ seat: Seat, _ window: CGRect?, _ action: Action? = nil,
                  on screen: CGRect = visible, words: CGSize = size) -> Seat {
            let p = OperationLayout.park(current: seat, visible: screen, size: words, window: window, action: action)
            let caption = OperationLayout.caption(orb: p.center, size: words, visible: screen, beside: p.beside)
            let body = CGRect(x: p.center.x - 24, y: p.center.y - 24, width: 48, height: 48)
            precondition(screen.contains(caption) && !caption.intersects(body))
            if let action { precondition(!action.blocks(caption) && !action.blocks(body)) }
            precondition(OperationLayout.park(current: p, visible: screen, size: words, window: window, action: action) == p,
                         "same geometry must not drift: \(p)")
            return p
        }
        func clear(_ seat: Seat, _ rect: CGRect, words: CGSize = size) {
            let text = OperationLayout.caption(orb: seat.center, size: words, visible: visible, beside: seat.beside)
            precondition(!text.intersects(rect) && rect.distance(to: seat.center) >= 32, "covered \(rect) by \(seat), \(text)")
        }

        // An action at the far end of the window used to leave the orb covering the title.
        let key = Action(CGRect(x: 62, y: 410, width: 40, height: 40))
        let first = park(notch, left, key)
        clear(first, left)
        precondition(park(first, left, Action(.init(origin: left.center, size: .zero))) == first)
        clear(park(first, right), right)
        clear(park(middle, visible.insetBy(dx: 160, dy: 175)), visible.insetBy(dx: 160, dy: 175))
        let narrow = CGRect(x: 0, y: 156, width: 1440, height: 712)
        let above = park(middle, narrow)
        precondition(above.beside)
        clear(above, narrow)
        // The caption alone overlaps after WebKit changes its measurement.
        let small = Seat(center: CGPoint(x: 842, y: 370))
        precondition(park(small, left, words: CGSize(width: 116, height: 36)) == small)
        let wide = CGSize(width: 520, height: 212)
        clear(park(small, left, words: wide), left, words: wide)
        // No safe outside region: tuck the words beside the orb in a corner, then switch corners.
        let corner = park(notch, visible)
        precondition(corner.beside && corner.center.y == visible.maxY - 50 && abs(corner.center.x - visible.midX) == 670)
        let text = OperationLayout.caption(orb: corner.center, size: size, visible: visible, beside: true)
        let relocated = park(corner, visible, Action(.init(origin: text.center, size: .zero)))
        precondition(relocated.center != corner.center)
        precondition(park(corner, visible, Action(visible, at: corner.center)).center != corner.center)
        let drag = Action(CGRect(origin: CGPoint(x: 1350, y: 800), size: .zero), from: CGPoint(x: 90, y: 106))
        precondition(park(middle, nil, drag) != middle)
        let offPath = Seat(center: CGPoint(x: 195, y: 540))
        precondition(park(offPath, nil, drag) == offPath)
        let neighbor = visible.offsetBy(dx: -1440, dy: -300)
        precondition(park(middle, neighbor, Action(neighbor)) == middle)
        let other = park(Seat(center: neighbor.center), neighbor, on: neighbor)
        precondition(neighbor.contains(other.center))
        precondition(park(middle, nil) == middle)
        // Sweep clicks, scroll points, and carets, including zero-width/height targets.
        var count = 0
        for x in stride(from: 0, through: 1440, by: 60) {
            for y in stride(from: 38, through: 868, by: 50) {
                let p = CGPoint(x: x, y: y)
                for window in [left, right, visible] {
                    _ = park(Seat(center: p), window, Action(.init(origin: p, size: .zero)))
                    count += 1
                }
            }
        }
        print("Window, caption, edge, drag, multi-display, stability and \(count) point checks passed")
    }
}
