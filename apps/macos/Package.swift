// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "OpenGenie",
    platforms: [.macOS(.v14)],
    targets: [
        .target(name: "AudioGuard"),
        .executableTarget(
            name: "OpenGenie",
            dependencies: ["AudioGuard"],
            path: "Sources/OpenGenie",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("Metal"),
                .linkedFramework("MetalKit"),
                .linkedFramework("QuartzCore"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("WebKit"),
                .linkedFramework("Carbon"),
                .linkedFramework("ApplicationServices"),
                .linkedFramework("AVFoundation"),
            ]
        )
    ]
)
