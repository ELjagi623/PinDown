// swift-tools-version:5.9
import PackageDescription

// The part of the iPhone app that talks to computers. It also builds on a Mac, so it can be tested against the real program.
let package = Package(
    name: "PinDownKit",
    platforms: [.iOS(.v16), .macOS(.v13)],
    products: [.library(name: "PinDownKit", targets: ["PinDownKit"])],
    targets: [
        .target(name: "PinDownKit"),
        .executableTarget(name: "partner", dependencies: ["PinDownKit"]),
        .testTarget(name: "PinDownKitTests", dependencies: ["PinDownKit"], resources: [.copy("vectors.json")]),
    ]
)
