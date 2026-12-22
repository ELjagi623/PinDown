import PinDownKit
import Security
import SwiftUI
import UserNotifications

@main struct PinDownApp: App {
    @StateObject private var model = Model()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            ContentView(helper: model.helper)
                .environmentObject(model)
                .preferredColorScheme(.light)
                .onOpenURL { model.invitation = Helper.Invitation($0) }
        }
        .onChange(of: phase) { model.moved(to: $0) }
    }
}

@MainActor final class Model: ObservableObject {
    let helper: Helper
    @Published var invitation: Helper.Invitation?           // a scanned code that waits for the user's yes
    @AppStorage("help") var help = true { didSet { helper.on = help } }
    @AppStorage("stay") var stay = true                     // go on in the background
    private let night = Night()

    init() {
        let device = UIDevice.current, tests = ProcessInfo.processInfo.arguments.contains("--fresh")
        device.isBatteryMonitoringEnabled = true
        #if DEBUG
        let words = ProcessInfo.processInfo.arguments           // see tests/with_apple.py
        if words.contains("--local") { Helper.allowLocalLinks() }
        #endif
        helper = Helper(name: UserDefaults.standard.string(forKey: "name") ?? device.name, kind: device.userInterfaceIdiom == .pad ? "ipad" : "iphone",
                        vault: tests ? Forgetful() : Keychain())
        helper.batteryLow = { device.batteryLevel >= 0 && device.batteryLevel < 0.2 && device.batteryState == .unplugged }
        helper.begun = { title, computer in Notice.show(title, computer) }
        helper.on = help
        #if DEBUG
        if let i = words.firstIndex(of: "--link"), i + 1 < words.count, let url = URL(string: words[i + 1]) {
            Task {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                invitation = Helper.Invitation(url)
            }
        }
        #endif
    }

    func rename(_ name: String) {
        let name = String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(40))
        guard !name.isEmpty else { return }
        UserDefaults.standard.set(name, forKey: "name")
        helper.name = name
        objectWillChange.send()
    }

    func moved(to phase: ScenePhase) {
        switch phase {
        case .active:
            night.end()
            helper.wake()
        case .background where help && !helper.computers.isEmpty: night.begin(long: stay)
        default: break
        }
    }
}

/// The keys of the pairs. They stay on this device and are readable after the first unlock, because the app works while the screen is off.
final class Keychain: Vault {
    private var query: [String: Any] { [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "app.pindown", kSecAttrAccount as String: "computers"] }

    func load() -> Data? {
        var found: CFTypeRef?
        return SecItemCopyMatching(query.merging([kSecReturnData as String: true]) { $1 } as CFDictionary, &found) == errSecSuccess ? found as? Data : nil
    }

    func save(_ data: Data) {
        let value = [kSecValueData as String: data] as [String: Any]
        if SecItemUpdate(query as CFDictionary, value as CFDictionary) == errSecItemNotFound {
            SecItemAdd(query.merging(value) { $1 }.merging([kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]) { $1 } as CFDictionary, nil)
        }
    }
}

final class Forgetful: Vault {
    func load() -> Data? { nil }
    func save(_ data: Data) {}
}

/// Tells the user that this device begins to download.
enum Notice {
    static func allow() { UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in } }

    static func show(_ title: String, _ computer: String) {
        let c = UNMutableNotificationContent()
        c.title = String(localized: "started")
        c.subtitle = computer
        c.body = title
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "start", content: c, trigger: nil))      // the next one replaces it
    }
}
