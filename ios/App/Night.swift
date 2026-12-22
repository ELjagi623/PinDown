import AVFoundation
import UIKit

/// Keeps the app at work while another app is in front or the screen is off. iOS stops apps after some seconds unless they
/// play sound, so this one plays silence, next to whatever else is playing. Without `long` only a transfer is finished.
@MainActor final class Night {
    private var player: AVAudioPlayer?, task = UIBackgroundTaskIdentifier.invalid, watcher: NSObjectProtocol?

    func begin(long: Bool) {
        end()
        task = UIApplication.shared.beginBackgroundTask { [weak self] in Task { @MainActor in self?.release() } }
        guard long else { return }
        play()
        watcher = NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] n in
            let over = n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt == AVAudioSession.InterruptionType.ended.rawValue
            if over { Task { @MainActor in self?.play() } }         // after a phone call
        }
    }

    func end() {
        player?.stop()
        player = nil
        if let watcher { NotificationCenter.default.removeObserver(watcher) }
        watcher = nil
        release()
    }

    private func release() {
        if task != .invalid { UIApplication.shared.endBackgroundTask(task) }
        task = .invalid
    }

    private func play() {
        try? AVAudioSession.sharedInstance().setCategory(.playback, options: .mixWithOthers)
        try? AVAudioSession.sharedInstance().setActive(true)
        player = try? AVAudioPlayer(data: Night.silence)
        player?.numberOfLoops = -1
        player?.play()
    }

    /// Two seconds of nothing as a WAV file: 8000 samples per second, 8 bits, one channel.
    private static let silence: Data = {
        let n: UInt32 = 16000
        let number = { (v: UInt32) in withUnsafeBytes(of: v.littleEndian) { Data($0) } }, short = { (v: UInt16) in withUnsafeBytes(of: v.littleEndian) { Data($0) } }
        return Data("RIFF".utf8) + number(36 + n) + Data("WAVEfmt ".utf8) + number(16) + short(1) + short(1) + number(8000) + number(8000) + short(1) + short(8)
            + Data("data".utf8) + number(n) + Data(repeating: 128, count: Int(n))
    }()
}
