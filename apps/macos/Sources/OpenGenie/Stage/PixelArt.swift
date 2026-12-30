import CoreGraphics

/// A tiny 1-bit bitmap. `X` = lit pixel. Rows top → bottom.
struct Bitmap {
    var rows: [String]
    var width: Int { rows.map { $0.count }.max() ?? 0 }
    var height: Int { rows.count }

    /// Lit pixel centers for a bitmap whose top-left cell starts at `origin`.
    func points(origin: CGPoint, cell: CGFloat) -> [CGPoint] {
        var out: [CGPoint] = []
        for (r, row) in rows.enumerated() {
            for (c, ch) in row.enumerated() where ch == "X" {
                out.append(CGPoint(x: origin.x + (CGFloat(c) + 0.5) * cell, y: origin.y + (CGFloat(r) + 0.5) * cell))
            }
        }
        return out
    }
    func size(cell: CGFloat) -> CGSize { CGSize(width: CGFloat(width) * cell, height: CGFloat(height) * cell) }

    func padded(toHeight h: Int) -> Bitmap {
        guard height < h else { return self }
        let top = (h - height) / 2, bottom = h - height - top
        let blank = String(repeating: ".", count: width)
        return Bitmap(rows: Array(repeating: blank, count: top) + rows + Array(repeating: blank, count: bottom))
    }
    func rotated90() -> Bitmap {   // clockwise
        let w = width, h = height
        let grid = rows.map { Array($0.padding(toLength: w, withPad: ".", startingAt: 0)) }
        var out: [String] = []
        for c in 0..<w { out.append(String((0..<h).reversed().map { grid[$0][c] })) }
        return Bitmap(rows: out)
    }
}

enum PixelFont {
    static let glyphs: [Character: [String]] = [
        "0": [".XXX.", "X...X", "X..XX", "X.X.X", "XX..X", "X...X", ".XXX."],
        "1": ["..X..", ".XX..", "..X..", "..X..", "..X..", "..X..", ".XXX."],
        "2": [".XXX.", "X...X", "....X", "...X.", "..X..", ".X...", "XXXXX"],
        "3": ["XXXXX", "...X.", "..X..", "...X.", "....X", "X...X", ".XXX."],
        "4": ["...X.", "..XX.", ".X.X.", "X..X.", "XXXXX", "...X.", "...X."],
        "5": ["XXXXX", "X....", "XXXX.", "....X", "....X", "X...X", ".XXX."],
        "6": ["..XX.", ".X...", "X....", "XXXX.", "X...X", "X...X", ".XXX."],
        "7": ["XXXXX", "....X", "...X.", "..X..", ".X...", ".X...", ".X..."],
        "8": [".XXX.", "X...X", "X...X", ".XXX.", "X...X", "X...X", ".XXX."],
        "9": [".XXX.", "X...X", "X...X", ".XXXX", "....X", "...X.", ".XX.."],
        "A": [".XXX.", "X...X", "X...X", "XXXXX", "X...X", "X...X", "X...X"],
        "B": ["XXXX.", "X...X", "X...X", "XXXX.", "X...X", "X...X", "XXXX."],
        "C": [".XXX.", "X...X", "X....", "X....", "X....", "X...X", ".XXX."],
        "D": ["XXX..", "X..X.", "X...X", "X...X", "X...X", "X..X.", "XXX.."],
        "E": ["XXXXX", "X....", "X....", "XXXX.", "X....", "X....", "XXXXX"],
        "F": ["XXXXX", "X....", "X....", "XXXX.", "X....", "X....", "X...."],
        "G": [".XXX.", "X...X", "X....", "X.XXX", "X...X", "X...X", ".XXXX"],
        "H": ["X...X", "X...X", "X...X", "XXXXX", "X...X", "X...X", "X...X"],
        "I": [".XXX.", "..X..", "..X..", "..X..", "..X..", "..X..", ".XXX."],
        "J": ["..XXX", "...X.", "...X.", "...X.", "...X.", "X..X.", ".XX.."],
        "K": ["X...X", "X..X.", "X.X..", "XX...", "X.X..", "X..X.", "X...X"],
        "L": ["X....", "X....", "X....", "X....", "X....", "X....", "XXXXX"],
        "M": ["X...X", "XX.XX", "X.X.X", "X.X.X", "X...X", "X...X", "X...X"],
        "N": ["X...X", "X...X", "XX..X", "X.X.X", "X..XX", "X...X", "X...X"],
        "O": [".XXX.", "X...X", "X...X", "X...X", "X...X", "X...X", ".XXX."],
        "P": ["XXXX.", "X...X", "X...X", "XXXX.", "X....", "X....", "X...."],
        "Q": [".XXX.", "X...X", "X...X", "X...X", "X.X.X", "X..X.", ".XX.X"],
        "R": ["XXXX.", "X...X", "X...X", "XXXX.", "X.X..", "X..X.", "X...X"],
        "S": [".XXXX", "X....", "X....", ".XXX.", "....X", "....X", "XXXX."],
        "T": ["XXXXX", "..X..", "..X..", "..X..", "..X..", "..X..", "..X.."],
        "U": ["X...X", "X...X", "X...X", "X...X", "X...X", "X...X", ".XXX."],
        "V": ["X...X", "X...X", "X...X", "X...X", "X...X", ".X.X.", "..X.."],
        "W": ["X...X", "X...X", "X...X", "X.X.X", "X.X.X", "X.X.X", ".X.X."],
        "X": ["X...X", "X...X", ".X.X.", "..X..", ".X.X.", "X...X", "X...X"],
        "Y": ["X...X", "X...X", ".X.X.", "..X..", "..X..", "..X..", "..X.."],
        "Z": ["XXXXX", "....X", "...X.", "..X..", ".X...", "X....", "XXXXX"],
        "!": ["..X..", "..X..", "..X..", "..X..", "..X..", ".....", "..X.."],
        "?": [".XXX.", "X...X", "....X", "...X.", "..X..", ".....", "..X.."],
        "+": [".....", "..X..", "..X..", "XXXXX", "..X..", "..X..", "....."],
        "-": [".....", ".....", ".....", "XXXXX", ".....", ".....", "....."],
        ".": [".....", ".....", ".....", ".....", ".....", ".....", "..X.."],
        ":": [".....", "..X..", ".....", ".....", ".....", "..X..", "....."],
        "/": ["....X", "....X", "...X.", "..X..", ".X...", "X....", "X...."],
        " ": ["...", "...", "...", "...", "...", "...", "..."],
        "✓": [".......", "......X", ".....X.", "X...X..", ".X.X...", "..X....", "......."],
        "✕": [".....", "X...X", ".X.X.", "..X..", ".X.X.", "X...X", "....."],
        "‖": [".X.X.", ".X.X.", ".X.X.", ".X.X.", ".X.X.", ".X.X.", ".X.X."],
        "⌘": ["XX...XX", "X.X.X.X", ".XXXXX.", "..X.X..", ".XXXXX.", "X.X.X.X", "XX...XX"],
        "⌥": [".......", "XX...XX", "..X....", "...X...", "....X..", ".....XX", "......."],
        "⇧": ["...X...", "..X.X..", ".X...X.", "XXX.XXX", "..X.X..", "..X.X..", "..XXX.."],
        "⌃": [".......", "...X...", "..X.X..", ".X...X.", "X.....X", ".......", "......."],
        "↩": ["......X", "......X", "..X...X", ".XXXXXX", "..X....", ".......", "......."],
        "⇥": [".......", "X...X..", "X....X.", "XXXXXXX", "X....X.", "X...X..", "......."],
        "←": [".......", "..X....", ".X.....", "XXXXXXX", ".X.....", "..X....", "......."],
        "→": [".......", "....X..", ".....X.", "XXXXXXX", ".....X.", "....X..", "......."],
        "↑": ["..X..", ".XXX.", "X.X.X", "..X..", "..X..", "..X..", "..X.."],
        "↓": ["..X..", "..X..", "..X..", "..X..", "X.X.X", ".XXX.", "..X.."],
        "⌫": [".......", "..XXXXX", ".X.X.X.", "X...X.X", ".X.X.X.", "..XXXXX", "......."],
    ]

    static func has(_ c: Character) -> Bool { glyphs[Character(c.uppercased())] != nil }

    /// Lays out `text` on one line of 7-row glyphs with 1 blank column between glyphs.
    static func bitmap(for text: String) -> Bitmap {
        var rows = Array(repeating: "", count: 7)
        var first = true
        for ch in text {
            let key = Character(String(ch).uppercased())
            guard let g = glyphs[key] else { continue }
            let b = Bitmap(rows: g).padded(toHeight: 7)
            for i in 0..<7 {
                rows[i] += (first ? "" : ".") + b.rows[i].padding(toLength: b.width, withPad: ".", startingAt: 0)
            }
            first = false
        }
        return Bitmap(rows: rows)
    }
}

enum PixelArt {
    /// Ghost pointer (filled arrow), hot spot at top-left cell.
    static let cursor = Bitmap(rows: [
        "X......",
        "XX.....",
        "XXX....",
        "XXXX...",
        "XXXXX..",
        "XXXXXX.",
        "XXXXXXX",
        "XXXX...",
        "XX.XX..",
        "X..XX..",
        "....XX.",
    ])
    static let chevronDown = Bitmap(rows: ["X.....X", ".X...X.", "..X.X..", "...X..."])
    static let ember = Bitmap(rows: [".XXX.", "XXXXX", "XXXXX", "XXXXX", ".XXX."])
}
