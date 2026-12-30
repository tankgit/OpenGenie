import Foundation

/// Only the matching stable DMG from this repository can enter the existing signed updater.
struct GitHubRelease {
    let version: String
    let url: URL
    let size: Int
    let sha256: String
    let notes: String
    let pubDate: String

    init?(data: Data) {
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              json["draft"] as? Bool == false, json["prerelease"] as? Bool == false,
              let tag = json["tag_name"] as? String,
              tag.range(of: #"^v?[0-9]+\.[0-9]+\.[0-9]+$"#, options: .regularExpression) != nil,
              let assets = json["assets"] as? [[String: Any]] else { return nil }
        let number = tag.hasPrefix("v") ? String(tag.dropFirst()) : tag
        let filename = "OpenGenie-\(number).dmg"
        let expected = "https://github.com/tankgit/OpenGenie/releases/download/\(tag)/\(filename)"
        guard let asset = assets.first(where: { $0["name"] as? String == filename }),
              asset["state"] as? String == "uploaded", asset["browser_download_url"] as? String == expected,
              let url = URL(string: expected), let size = asset["size"] as? Int, size > 0,
              let digest = asset["digest"] as? String,
              digest.range(of: #"^sha256:[0-9a-f]{64}$"#, options: .regularExpression) != nil else { return nil }
        self.version = number
        self.url = url
        self.size = size
        self.sha256 = String(digest.dropFirst(7))
        self.notes = json["body"] as? String ?? ""
        self.pubDate = json["published_at"] as? String ?? ""
    }
}
