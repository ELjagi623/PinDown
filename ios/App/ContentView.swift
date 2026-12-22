import PinDownKit
import SwiftUI

extension Color {
    static let blue1 = Color(red: 0, green: 113 / 255, blue: 227 / 255), green1 = Color(red: 52 / 255, green: 199 / 255, blue: 89 / 255)
    static let ink = Color(red: 29 / 255, green: 29 / 255, blue: 31 / 255), soft = Color(red: 110 / 255, green: 110 / 255, blue: 115 / 255)
    static let fill = Color(red: 242 / 255, green: 242 / 255, blue: 247 / 255), track = Color(red: 233 / 255, green: 233 / 255, blue: 238 / 255)
}

/// White, few words, the dial of the computer version in small.
struct ContentView: View {
    @EnvironmentObject private var model: Model
    @ObservedObject var helper: Helper
    @State private var scanning = false
    @State private var naming = false
    @State private var name = ""
    @State private var failed = false
    @State private var pairing = false
    @State private var leaving: Computer? = nil

    init(helper: Helper) { self.helper = helper }

    var body: some View {
        whole
            .sheet(isPresented: $scanning) { ScannerSheet { found in scanning = false; model.invitation = found } }
            .alert("device_name", isPresented: $naming) {
                TextField("device_name", text: $name)
                Button("cancel", role: .cancel) {}
                Button("ok") { model.rename(name) }
            }
        #if DEBUG
            .task(id: model.invitation) {
                if let i = model.invitation, ProcessInfo.processInfo.arguments.contains("--agree") { model.invitation = nil; pair(i) }     // nobody is there to tap
            }
        #endif
    }

    /// With the questions about pairs. In parts, because the compiler gives up on one long expression.
    private var whole: some View {
        page
            .alert("pair_title \(asked)", isPresented: asking, presenting: model.invitation) { i in
                Button("cancel", role: .cancel) {}
                Button("pair") { pair(i) }
            } message: { _ in Text("pair_note") }
            .alert("pair_failed", isPresented: $failed) { Button("ok", role: .cancel) {} } message: { Text("pair_failed_note") }
            .alert("unpair_title \(left)", isPresented: parting, presenting: leaving) { c in
                Button("cancel", role: .cancel) {}
                Button("unpair", role: .destructive) { helper.forget(c.id) }
            }
    }

    private var page: some View {
        ScrollView {
            VStack(spacing: 28) {
                HStack {
                    Text(verbatim: "PinDown").font(.system(size: 28, weight: .bold)).foregroundStyle(Color.ink)
                    Spacer()
                }
                Dial(speed: model.help ? helper.speed : 0).frame(width: 236, height: 206)
                VStack(spacing: 4) {
                    Text(LocalizedStringKey(status.0)).font(.system(size: 20, weight: .semibold)).foregroundStyle(Color.ink).accessibilityIdentifier("status")
                    Text(LocalizedStringKey(status.1)).font(.system(size: 14)).foregroundStyle(Color.soft).multilineTextAlignment(.center)
                }
                computers
                settings
            }
            .padding(.horizontal, 22).padding(.vertical, 16).frame(maxWidth: 560).frame(maxWidth: .infinity)
        }
        .background(Color.white)
        .tint(.blue1)
    }

    private var asked: String { model.invitation?.name ?? "" }
    private var left: String { leaving?.name ?? "" }
    private var parting: Binding<Bool> { Binding { leaving != nil } set: { if !$0 { leaving = nil } } }
    private var asking: Binding<Bool> { Binding { model.invitation != nil } set: { if !$0 { model.invitation = nil } } }

    private func pair(_ i: Helper.Invitation) {
        pairing = true
        Task {
            failed = await !helper.pair(i)
            pairing = false
            if !failed && !ProcessInfo.processInfo.arguments.contains("--agree") { Notice.allow() }
        }
    }

    private var status: (String, String) {
        if pairing { return ("pairing", " ") }
        if helper.computers.isEmpty { return ("not_paired", "not_paired_note") }
        if !model.help { return ("off", "off_note") }
        switch helper.trouble {
        case "none": return ("no_wifi", "wifi_only")
        case "metered": return ("no_metered", "wifi_only")
        case "low": return ("no_battery", "no_battery_note")
        default: break
        }
        if helper.states.values.contains(.helping) { return ("helping", "helping_note") }
        if helper.states.values.contains(.ready) { return ("waiting", "waiting_note") }
        return ("searching", "searching_note")
    }

    private var computers: some View {
        Card {
            ForEach(helper.computers) { c in
                Row(line: c.id != helper.computers.first?.id) {
                    Circle().fill([.ready, .helping].contains(helper.states[c.id]) ? Color.green1 : Color.track).frame(width: 8, height: 8)
                    Text(verbatim: c.name).lineLimit(1)
                    Spacer()
                    Text(LocalizedStringKey(word(helper.states[c.id]))).foregroundStyle(Color.soft)
                    Button { leaving = c } label: { Image(systemName: "xmark").font(.system(size: 13, weight: .semibold)).foregroundStyle(Color.soft).frame(width: 32, height: 44) }
                        .accessibilityLabel(Text("unpair"))
                }
            }
            Row(line: !helper.computers.isEmpty) {
                Button { scanning = true } label: { Label("add_computer", systemImage: "qrcode.viewfinder").fontWeight(.semibold).frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle()) }
                    .accessibilityIdentifier("add")
            }
        }
    }

    private func word(_ s: Helper.State?) -> String { s == .forgotten ? "again" : s == .searching || s == nil ? "away" : s == .helping ? "helping" : "ready" }

    private var settings: some View {
        Card {
            Row(line: false) { Toggle("help", isOn: $model.help) }
            Row(line: true) {
                Toggle(isOn: $model.stay) {
                    VStack(alignment: .leading, spacing: 2) { Text("stay"); Text("stay_note").font(.system(size: 13)).foregroundStyle(Color.soft) }
                }
            }
            Row(line: true) {
                Button { name = helper.name; naming = true } label: {
                    HStack { Text("device_name").foregroundStyle(Color.ink); Spacer(); Text(verbatim: helper.name).foregroundStyle(Color.soft).lineLimit(1) }.contentShape(Rectangle())
                }
            }
            Row(line: true) {
                Text("total")
                Spacer()
                Text(verbatim: ByteCountFormatter.string(fromByteCount: helper.passed, countStyle: .decimal)).foregroundStyle(Color.soft).monospacedDigit()
            }
        }
    }
}

struct Card<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        VStack(spacing: 0) { content }.padding(.horizontal, 16).background(Color.fill, in: RoundedRectangle(cornerRadius: 16, style: .continuous)).font(.system(size: 16)).foregroundStyle(Color.ink)
    }
}

struct Row<Content: View>: View {
    let line: Bool
    @ViewBuilder let content: Content
    var body: some View {
        VStack(spacing: 0) {
            if line { Rectangle().fill(Color.black.opacity(0.08)).frame(height: 0.5) }
            HStack(spacing: 10) { content }.padding(.vertical, 8).frame(minHeight: 52)
        }
    }
}

/// 270 degrees, as in the window on the computer. The scale grows with the speed.
struct Dial: View {
    let speed: Double
    private var mega: Double { speed / 1e6 }
    private var top: Double {
        let steps: [Double] = [1, 2, 5, 10, 20, 50, 100, 200]
        return steps.first { mega <= $0 * 0.92 } ?? 500
    }

    var body: some View {
        let part = min(mega / max(top, 10), 1)
        ZStack {
            arc(1).stroke(Color.track, style: StrokeStyle(lineWidth: 16, lineCap: .round))
            arc(part).stroke(Color.blue1, style: StrokeStyle(lineWidth: 16, lineCap: .round)).opacity(part < 0.004 ? 0 : 1)
            VStack(spacing: 0) {
                Text(verbatim: String(format: mega >= 99.95 ? "%.0f" : "%.1f", mega)).font(.system(size: 52, weight: .bold)).monospacedDigit().foregroundStyle(Color.ink)
                Text(verbatim: "MB/s").font(.system(size: 14, weight: .medium)).foregroundStyle(Color.soft)
            }
        }
        .animation(.easeOut(duration: 0.8), value: part)
        .accessibilityElement(children: .combine)
    }

    private func arc(_ f: Double) -> some Shape { Arc(end: f) }

    private struct Arc: Shape {
        var end: Double
        var animatableData: Double { get { end } set { end = newValue } }
        func path(in r: CGRect) -> Path {
            var p = Path()
            p.addArc(center: CGPoint(x: r.midX, y: r.minY + r.width / 2), radius: r.width / 2 - 8, startAngle: .degrees(135), endAngle: .degrees(135 + 270 * end), clockwise: false)
            return p
        }
    }
}
