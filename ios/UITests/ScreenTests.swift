import XCTest

final class ScreenTests: XCTestCase {
    private func open(_ language: String) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["--fresh", "--local", "-AppleLanguages", "(\(language))"]
        app.launch()
        return app
    }

    private func shot(_ name: String) {
        let a = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        a.name = name
        a.lifetime = .keepAlways
        add(a)
    }

    func testBothLanguages() {
        for (language, words) in [("en", "Not paired"), ("zh-Hans", "未配对")] {
            let app = open(language)
            XCTAssertTrue(app.staticTexts[words].waitForExistence(timeout: 20))
            shot("main-\(language)")
            app.terminate()
        }
    }

    /// The environment holds the link of a real PinDown that waits on this Mac: scan, agree, be connected.
    @available(iOS 16.4, *)
    func testPairsWithTheComputer() throws {
        guard let link = ProcessInfo.processInfo.environment["PINDOWN_LINK"], let url = URL(string: link) else { throw XCTSkip("no computer") }
        let app = open("en")
        XCTAssertTrue(app.staticTexts["Not paired"].waitForExistence(timeout: 20))
        app.open(url)
        let pair = app.alerts.buttons["Pair"]
        XCTAssertTrue(pair.waitForExistence(timeout: 15))
        shot("ask")
        pair.tap()
        let system = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let end = Date().addingTimeInterval(45)
        var done = false
        while Date() < end && !done {
            for word in ["Allow", "OK"] where system.alerts.buttons[word].exists { system.alerts.buttons[word].tap() }
            done = app.staticTexts["Standby"].exists || app.staticTexts["Downloading"].exists
            usleep(300_000)
        }
        shot("paired")
        XCTAssertTrue(done)
        // The computer now downloads with this device; it says itself how that went.
        sleep(20)
        shot("helped")
    }
}
