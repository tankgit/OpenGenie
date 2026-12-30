import Foundation

@main struct ReleaseTests {
    static func main() throws {
        var asset: [String: Any] = ["name": "OpenGenie-1.2.3.dmg", "size": 42, "state": "uploaded",
            "browser_download_url": "https://github.com/tankgit/OpenGenie/releases/download/v1.2.3/OpenGenie-1.2.3.dmg",
            "digest": "sha256:" + String(repeating: "a", count: 64)]
        func parse(_ version: String = "v1.2.3", preview: Bool = false) throws -> GitHubRelease? {
            let params: [String: Any] = ["tag_name": version, "draft": false, "prerelease": preview, "assets": [asset]]
            return GitHubRelease(data: try JSONSerialization.data(withJSONObject: params))
        }
        let valid = try parse(), invalid = try parse("../1.2.3"), preview = try parse(preview: true)
        precondition(valid?.version == "1.2.3" && invalid == nil && preview == nil)
        asset["browser_download_url"] = "https://example.org/OpenGenie-1.2.3.dmg"
        let wrongOrigin = try parse()
        precondition(wrongOrigin == nil)
        asset["browser_download_url"] = valid?.url.absoluteString
        asset.removeValue(forKey: "digest")
        let missingHash = try parse()
        precondition(missingHash == nil)
        print("GitHub Release asset checks passed")
    }
}
