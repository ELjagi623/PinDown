import AVFoundation
import PinDownKit
import SwiftUI

/// The camera, looking for the code on the computer's screen.
struct ScannerSheet: View {
    let found: (Helper.Invitation) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var allowed: Bool?

    var body: some View {
        VStack(spacing: 20) {
            HStack {
                Text("add_computer").font(.system(size: 20, weight: .bold))
                Spacer()
                Button("cancel") { dismiss() }.fontWeight(.semibold)
            }
            ZStack {
                Color.fill
                if allowed == true { Camera(found: found) }
                if allowed == false {
                    VStack(spacing: 12) {
                        Text("camera_off").multilineTextAlignment(.center).foregroundStyle(Color.soft)
                        Button("open_settings") { UIApplication.shared.open(URL(string: UIApplication.openSettingsURLString)!) }.fontWeight(.semibold)
                    }.padding()
                }
            }
            .aspectRatio(1, contentMode: .fit).clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            Text("scan_note").font(.system(size: 15)).foregroundStyle(Color.soft).multilineTextAlignment(.center)
            Spacer()
        }
        .padding(22).foregroundStyle(Color.ink).background(Color.white)
        .task { allowed = await AVCaptureDevice.requestAccess(for: .video) }
    }
}

private struct Camera: UIViewRepresentable {
    let found: (Helper.Invitation) -> Void

    func makeCoordinator() -> Eye { Eye(found) }
    func makeUIView(context: Context) -> Screen { let v = Screen(); context.coordinator.look(in: v); return v }
    func updateUIView(_ v: Screen, context: Context) {}
    static func dismantleUIView(_ v: Screen, coordinator: Eye) { coordinator.stop() }

    final class Screen: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var preview: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
    }

    final class Eye: NSObject, AVCaptureMetadataOutputObjectsDelegate {
        private let found: (Helper.Invitation) -> Void, session = AVCaptureSession(), queue = DispatchQueue(label: "app.pindown.camera")
        private var done = false
        init(_ found: @escaping (Helper.Invitation) -> Void) { self.found = found }

        func look(in v: Screen) {
            v.preview.session = session
            v.preview.videoGravity = .resizeAspectFill
            queue.async { [self] in
                guard let camera = AVCaptureDevice.default(for: .video), let input = try? AVCaptureDeviceInput(device: camera), session.canAddInput(input) else { return }
                let output = AVCaptureMetadataOutput()
                session.addInput(input)
                guard session.canAddOutput(output) else { return }
                session.addOutput(output)
                output.setMetadataObjectsDelegate(self, queue: .main)
                output.metadataObjectTypes = [.qr]
                session.startRunning()
            }
        }

        func stop() { queue.async { [session] in session.stopRunning() } }

        func metadataOutput(_ output: AVCaptureMetadataOutput, didOutput objects: [AVMetadataObject], from connection: AVCaptureConnection) {
            guard !done, let text = objects.lazy.compactMap({ ($0 as? AVMetadataMachineReadableCodeObject)?.stringValue }).first,
                  let url = URL(string: text), let i = Helper.Invitation(url) else { return }
            done = true
            found(i)
        }
    }
}
