import Foundation
import Capacitor
import AVFoundation
import UIKit

/// Native barcode scanner using `AVCaptureSession` + `AVCaptureMetadataOutput`.
///
/// Replaces the heavy JS `html5-qrcode` webview camera pipeline on iOS with a
/// zero-bundle-cost full-screen native modal supporting EAN-13, EAN-8, UPC-E,
/// Code 128, Code 39, and QR codes, with Close and Torch controls.
///
/// Registered by hand in `MainViewController.capacitorDidLoad()`.
@objc(BarcodeScannerPlugin)
public class BarcodeScannerPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "BarcodeScannerPlugin"
    public let jsName = "BarcodeScanner"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "scan", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "isAvailable", returnType: CAPPluginReturnPromise)
    ]

    /// Accessed only on the main queue.
    private var activeCall: CAPPluginCall?

    @objc func isAvailable(_ call: CAPPluginCall) {
        call.resolve(["available": AVCaptureDevice.default(for: .video) != nil])
    }

    @objc func scan(_ call: CAPPluginCall) {
        guard AVCaptureDevice.default(for: .video) != nil else {
            call.reject("Camera is not available on this device.", "UNAVAILABLE")
            return
        }

        let status = AVCaptureDevice.authorizationStatus(for: .video)
        switch status {
        case .authorized:
            presentScannerOnMain(call)
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    if granted {
                        self.presentScannerOnMain(call)
                    } else {
                        call.reject(
                            "Camera permission denied. Enable Camera access in Settings to scan barcodes.",
                            "PERMISSION_DENIED"
                        )
                    }
                }
            }
        case .denied, .restricted:
            call.reject(
                "Camera permission denied. Enable Camera access in Settings to scan barcodes.",
                "PERMISSION_DENIED"
            )
        @unknown default:
            call.reject("Camera permission denied.", "PERMISSION_DENIED")
        }
    }

    private func presentScannerOnMain(_ call: CAPPluginCall) {
        let work = { [weak self] in
            guard let self = self else { return }
            guard self.activeCall == nil else {
                call.reject("Barcode scanner is already open.", "BUSY")
                return
            }
            guard let hostVC = self.topPresenter() else {
                call.reject("Unable to present barcode scanner.", "UNAVAILABLE")
                return
            }

            self.activeCall = call
            let scannerVC = BarcodeScannerViewController { [weak self] outcome in
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    let pending = self.activeCall
                    self.activeCall = nil
                    switch outcome {
                    case .scanned(let code, let format):
                        pending?.resolve([
                            "code": code,
                            "format": format,
                            "cancelled": false
                        ])
                    case .cancelled:
                        pending?.resolve(["cancelled": true])
                    case .failed(let message):
                        pending?.reject(message, "UNAVAILABLE")
                    }
                }
            }
            scannerVC.modalPresentationStyle = .fullScreen
            hostVC.present(scannerVC, animated: true)
        }

        if Thread.isMainThread {
            work()
        } else {
            DispatchQueue.main.async(execute: work)
        }
    }

    private func topPresenter() -> UIViewController? {
        guard var current = bridge?.viewController else { return nil }
        while let presented = current.presentedViewController {
            current = presented
        }
        return current
    }
}

// MARK: - Full-screen scanner modal

private enum BarcodeScanOutcome {
    case scanned(code: String, format: String)
    case cancelled
    case failed(String)
}

private final class BarcodeScannerViewController: UIViewController,
    AVCaptureMetadataOutputObjectsDelegate,
    UIAdaptivePresentationControllerDelegate
{
    private static let supportedObjectTypes: [AVMetadataObject.ObjectType] = [
        .ean13, .ean8, .upce, .code128, .code39, .qr
    ]

    private let onComplete: (BarcodeScanOutcome) -> Void
    private let session = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "com.example.autome.barcode.session")
    private var captureDevice: AVCaptureDevice?
    private var previewLayer: AVCaptureVideoPreviewLayer?

    private let scrimLayer = CAShapeLayer()
    private let reticleLayer = CAShapeLayer()
    private let closeButton = UIButton(type: .system)
    private let torchButton = UIButton(type: .system)
    private let hintLabel = UILabel()

    private var torchEnabled = false
    private var didFinish = false

    init(onComplete: @escaping (BarcodeScanOutcome) -> Void) {
        self.onComplete = onComplete
        super.init(nibName: nil, bundle: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is not supported")
    }

    deinit {
        stopSessionAsync()
    }

    override var preferredStatusBarStyle: UIStatusBarStyle { .lightContent }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
        presentationController?.delegate = self

        let preview = AVCaptureVideoPreviewLayer(session: session)
        preview.videoGravity = .resizeAspectFill
        preview.frame = view.bounds
        view.layer.addSublayer(preview)
        self.previewLayer = preview

        setupOverlayUI()
        configureAndStartSession()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
        updatePreviewOrientation()
        layoutReticle()
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        if isBeingDismissed && !didFinish {
            stopSessionAsync()
            didFinish = true
            onComplete(.cancelled)
        }
    }

    // ─── Overlay UI ──────────────────────────────────────────────────────

    private func setupOverlayUI() {
        scrimLayer.fillRule = .evenOdd
        scrimLayer.fillColor = UIColor.black.withAlphaComponent(0.52).cgColor
        view.layer.addSublayer(scrimLayer)

        reticleLayer.fillColor = UIColor.clear.cgColor
        reticleLayer.strokeColor = UIColor.white.withAlphaComponent(0.9).cgColor
        reticleLayer.lineWidth = 2.0
        view.layer.addSublayer(reticleLayer)

        configurePillButton(closeButton, systemName: "xmark", accessibilityLabel: "Close scanner")
        closeButton.addTarget(self, action: #selector(handleCloseTap), for: .touchUpInside)

        configurePillButton(torchButton, systemName: "flashlight.off.fill", accessibilityLabel: "Toggle flashlight")
        torchButton.addTarget(self, action: #selector(handleTorchTap), for: .touchUpInside)
        torchButton.isHidden = true

        hintLabel.text = "Align barcode within frame"
        hintLabel.font = .monospacedSystemFont(ofSize: 13, weight: .medium)
        hintLabel.textColor = UIColor.white.withAlphaComponent(0.92)
        hintLabel.textAlignment = .center
        hintLabel.translatesAutoresizingMaskIntoConstraints = false

        view.addSubview(closeButton)
        view.addSubview(torchButton)
        view.addSubview(hintLabel)

        let guide = view.safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            closeButton.topAnchor.constraint(equalTo: guide.topAnchor, constant: 16),
            closeButton.leadingAnchor.constraint(equalTo: guide.leadingAnchor, constant: 16),
            closeButton.widthAnchor.constraint(equalToConstant: 44),
            closeButton.heightAnchor.constraint(equalToConstant: 44),

            torchButton.topAnchor.constraint(equalTo: guide.topAnchor, constant: 16),
            torchButton.trailingAnchor.constraint(equalTo: guide.trailingAnchor, constant: -16),
            torchButton.widthAnchor.constraint(equalToConstant: 44),
            torchButton.heightAnchor.constraint(equalToConstant: 44),

            hintLabel.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            hintLabel.bottomAnchor.constraint(equalTo: guide.bottomAnchor, constant: -40),
            hintLabel.leadingAnchor.constraint(greaterThanOrEqualTo: guide.leadingAnchor, constant: 20),
            hintLabel.trailingAnchor.constraint(lessThanOrEqualTo: guide.trailingAnchor, constant: -20)
        ])
    }

    private func configurePillButton(_ button: UIButton, systemName: String, accessibilityLabel: String) {
        let cfg = UIImage.SymbolConfiguration(pointSize: 17, weight: .semibold)
        button.setImage(UIImage(systemName: systemName, withConfiguration: cfg), for: .normal)
        button.tintColor = .white
        button.backgroundColor = UIColor.black.withAlphaComponent(0.55)
        button.layer.cornerRadius = 22
        button.layer.borderWidth = 1
        button.layer.borderColor = UIColor.white.withAlphaComponent(0.22).cgColor
        button.accessibilityLabel = accessibilityLabel
        button.translatesAutoresizingMaskIntoConstraints = false
    }

    private func layoutReticle() {
        let bounds = view.bounds
        let width = min(bounds.width * 0.78, 320)
        let height = min(width * 0.62, 210)
        let reticleRect = CGRect(
            x: (bounds.width - width) / 2.0,
            y: (bounds.height - height) / 2.0,
            width: width,
            height: height
        )

        let outer = UIBezierPath(rect: bounds)
        let cutout = UIBezierPath(roundedRect: reticleRect, cornerRadius: 14)
        outer.append(cutout)
        scrimLayer.frame = bounds
        scrimLayer.path = outer.cgPath

        reticleLayer.frame = bounds
        reticleLayer.path = cutout.cgPath
    }

    private func updatePreviewOrientation() {
        guard let connection = previewLayer?.connection,
              let orientation = view.window?.windowScene?.interfaceOrientation else { return }

        if #available(iOS 17.0, *) {
            let angle: CGFloat
            switch orientation {
            case .portrait: angle = 90
            case .portraitUpsideDown: angle = 270
            case .landscapeLeft: angle = 180
            case .landscapeRight: angle = 0
            default: angle = 90
            }
            if connection.isVideoRotationAngleSupported(angle) {
                connection.videoRotationAngle = angle
            }
        } else {
            if connection.isVideoOrientationSupported {
                switch orientation {
                case .portrait: connection.videoOrientation = .portrait
                case .portraitUpsideDown: connection.videoOrientation = .portraitUpsideDown
                case .landscapeLeft: connection.videoOrientation = .landscapeLeft
                case .landscapeRight: connection.videoOrientation = .landscapeRight
                default: connection.videoOrientation = .portrait
                }
            }
        }
    }

    // ─── Capture session lifecycle ───────────────────────────────────────

    private func configureAndStartSession() {
        sessionQueue.async { [weak self] in
            guard let self = self else { return }
            guard let device = AVCaptureDevice.default(for: .video) else {
                self.finishOnMain(.failed("Camera is not available on this device."))
                return
            }

            do {
                let input = try AVCaptureDeviceInput(device: device)
                self.session.beginConfiguration()
                var committed = false
                defer {
                    if !committed {
                        self.session.commitConfiguration()
                    }
                }
                self.session.sessionPreset = .high

                guard self.session.canAddInput(input) else {
                    self.finishOnMain(.failed("Could not attach camera input."))
                    return
                }
                self.session.addInput(input)

                let metadataOutput = AVCaptureMetadataOutput()
                guard self.session.canAddOutput(metadataOutput) else {
                    self.finishOnMain(.failed("Could not attach barcode metadata output."))
                    return
                }
                self.session.addOutput(metadataOutput)
                metadataOutput.setMetadataObjectsDelegate(self, queue: .main)

                // Intersect with availableMetadataObjectTypes to avoid
                // NSInvalidArgumentException on devices with restricted types.
                let available = Set(metadataOutput.availableMetadataObjectTypes)
                metadataOutput.metadataObjectTypes = Self.supportedObjectTypes.filter { available.contains($0) }

                self.session.commitConfiguration()
                committed = true
                self.captureDevice = device
                self.session.startRunning()

                let hasTorch = device.hasTorch
                DispatchQueue.main.async { [weak self] in
                    self?.torchButton.isHidden = !hasTorch
                    self?.updatePreviewOrientation()
                }
            } catch {
                self.finishOnMain(.failed("Could not start camera: \(error.localizedDescription)"))
            }
        }
    }

    private func stopSessionAsync() {
        let captureSession = self.session
        let device = self.captureDevice
        sessionQueue.async {
            if let device = device, device.hasTorch, device.torchMode != .off {
                if (try? device.lockForConfiguration()) != nil {
                    device.torchMode = .off
                    device.unlockForConfiguration()
                }
            }
            if captureSession.isRunning {
                captureSession.stopRunning()
            }
        }
    }

    // ─── Actions & delegates ─────────────────────────────────────────────

    @objc private func handleCloseTap() {
        finishOnMain(.cancelled)
    }

    @objc private func handleTorchTap() {
        let nextState = !torchEnabled
        torchEnabled = nextState
        let icon = nextState ? "flashlight.on.fill" : "flashlight.off.fill"
        let cfg = UIImage.SymbolConfiguration(pointSize: 17, weight: .semibold)
        torchButton.setImage(UIImage(systemName: icon, withConfiguration: cfg), for: .normal)

        sessionQueue.async { [weak self] in
            guard let device = self?.captureDevice, device.hasTorch else { return }
            do {
                try device.lockForConfiguration()
                device.torchMode = nextState ? .on : .off
                device.unlockForConfiguration()
            } catch {
                // Non-fatal: revert button state on main thread.
                DispatchQueue.main.async { [weak self] in
                    guard let self = self else { return }
                    self.torchEnabled = !nextState
                    let fallbackIcon = self.torchEnabled ? "flashlight.on.fill" : "flashlight.off.fill"
                    self.torchButton.setImage(UIImage(systemName: fallbackIcon, withConfiguration: cfg), for: .normal)
                }
            }
        }
    }

    func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
        if !didFinish {
            stopSessionAsync()
            didFinish = true
            onComplete(.cancelled)
        }
    }

    func metadataOutput(
        _ output: AVCaptureMetadataOutput,
        didOutput metadataObjects: [AVMetadataObject],
        from connection: AVCaptureConnection
    ) {
        guard !didFinish else { return }
        for obj in metadataObjects {
            guard let readable = obj as? AVMetadataMachineReadableCodeObject,
                  let code = readable.stringValue, !code.isEmpty else { continue }
            let format = Self.formatName(for: readable.type)
            let feedback = UINotificationFeedbackGenerator()
            feedback.notificationOccurred(.success)
            finishOnMain(.scanned(code: code, format: format))
            return
        }
    }

    private func finishOnMain(_ outcome: BarcodeScanOutcome) {
        let work = { [weak self] in
            guard let self = self, !self.didFinish else { return }
            self.didFinish = true
            self.stopSessionAsync()
            let complete = self.onComplete
            if self.presentingViewController != nil {
                self.dismiss(animated: true) {
                    complete(outcome)
                }
            } else {
                complete(outcome)
            }
        }
        if Thread.isMainThread {
            work()
        } else {
            DispatchQueue.main.async(execute: work)
        }
    }

    private static func formatName(for type: AVMetadataObject.ObjectType) -> String {
        switch type {
        case .ean13: return "ean13"
        case .ean8: return "ean8"
        case .upce: return "upce"
        case .code128: return "code128"
        case .code39: return "code39"
        case .qr: return "qr"
        default: return type.rawValue
        }
    }
}
