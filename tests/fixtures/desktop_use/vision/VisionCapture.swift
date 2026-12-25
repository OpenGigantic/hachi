import CoreGraphics
import CoreMedia
import CoreVideo
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers
import os

struct CapturedFrame: @unchecked Sendable {
    let image: CGImage
    let sequence: UInt64
    let captureDurationMs: Double
    let capturedAtNs: UInt64
}

enum CaptureMode: String, Codable {
    case onDemand = "on_demand"
    case warmStream = "warm_stream"
}

enum CaptureScope: String, Codable {
    case window
    case display
}

enum ImageFormat: String, Codable {
    case png
    case jpeg

    var fileExtension: String {
        switch self {
        case .png: return "png"
        case .jpeg: return "jpg"
        }
    }

    var utTypeIdentifier: String {
        switch self {
        case .png: return UTType.png.identifier
        case .jpeg: return UTType.jpeg.identifier
        }
    }
}

struct EncodedImageStats {
    let encodeMs: Double
    let byteCount: Int
}

enum CaptureError: Error, Equatable {
    case windowNotFound
    case streamTimeout
    case imageConversionFailed
    case pngEncodeFailed
}

private struct SendablePixelBuffer: @unchecked Sendable {
    let value: CVPixelBuffer
}

private func extractCompletePixelBuffer(from sampleBuffer: CMSampleBuffer) -> SendablePixelBuffer? {
    guard let attachments = CMSampleBufferGetSampleAttachmentsArray(
        sampleBuffer,
        createIfNecessary: false
    ) as? [[SCStreamFrameInfo: Any]],
        let statusRaw = attachments.first?[.status] as? Int,
        let status = SCFrameStatus(rawValue: statusRaw),
        status == .complete
    else {
        return nil
    }
    guard let buf = CMSampleBufferGetImageBuffer(sampleBuffer) else { return nil }
    return SendablePixelBuffer(value: buf)
}

private func cgImage(from pixelBuffer: CVPixelBuffer) -> CGImage? {
    CVPixelBufferLockBaseAddress(pixelBuffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, .readOnly) }

    let width = CVPixelBufferGetWidth(pixelBuffer)
    let height = CVPixelBufferGetHeight(pixelBuffer)
    let bytesPerRow = CVPixelBufferGetBytesPerRow(pixelBuffer)
    guard let baseAddress = CVPixelBufferGetBaseAddress(pixelBuffer) else {
        return nil
    }
    let byteCount = bytesPerRow * height
    let copied = Data(bytes: baseAddress, count: byteCount)
    guard let provider = CGDataProvider(data: copied as CFData) else {
        return nil
    }
    let bitmapInfo = CGBitmapInfo.byteOrder32Little.rawValue
        | CGImageAlphaInfo.premultipliedFirst.rawValue
    return CGImage(
        width: width,
        height: height,
        bitsPerComponent: 8,
        bitsPerPixel: 32,
        bytesPerRow: bytesPerRow,
        space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGBitmapInfo(rawValue: bitmapInfo),
        provider: provider,
        decode: nil,
        shouldInterpolate: false,
        intent: .defaultIntent
    )
}

func findSCWindow(windowID: CGWindowID) async throws -> SCWindow {
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    guard let match = content.windows.first(where: { $0.windowID == windowID }) else {
        throw CaptureError.windowNotFound
    }
    return match
}

func makeDisplayFilter(displayID: CGDirectDisplayID) async throws -> (SCDisplay, SCContentFilter) {
    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
    guard let display = content.displays.first(where: { $0.displayID == displayID })
        ?? content.displays.first
    else {
        throw CaptureError.windowNotFound
    }
    let selfPID = getpid()
    let excludedApps = content.applications.filter {
        $0.processID == selfPID
            || $0.bundleIdentifier == "org.opengigantic.hachi.desktop-vision"
            || $0.applicationName == "Hachi Desktop Helper"
    }
    let filter = SCContentFilter(
        display: display,
        excludingApplications: excludedApps,
        exceptingWindows: []
    )
    return (display, filter)
}

func makeStreamConfiguration(
    logicalSize: CGSize,
    captureScale: Double,
    fps: Int32 = 30,
    maxDimension: Int? = nil,
    ignoreWindowShadows: Bool = true
) -> SCStreamConfiguration {
    let config = SCStreamConfiguration()
    var width = Double(logicalSize.width) * captureScale
    var height = Double(logicalSize.height) * captureScale
    if let cap = maxDimension, cap > 0 {
        let longest = max(width, height)
        if longest > Double(cap) {
            let ratio = Double(cap) / longest
            width *= ratio
            height *= ratio
        }
    }
    config.width = max(1, Int(width.rounded()))
    config.height = max(1, Int(height.rounded()))
    config.pixelFormat = kCVPixelFormatType_32BGRA
    config.showsCursor = false
    config.ignoreShadowsSingleWindow = ignoreWindowShadows
    config.scalesToFit = true
    config.queueDepth = 3
    config.minimumFrameInterval = CMTime(value: 1, timescale: fps)
    return config
}

func makeWindowStreamConfiguration(
    window: SCWindow,
    captureScale: Double,
    fps: Int32 = 30,
    maxDimension: Int? = nil
) -> SCStreamConfiguration {
    makeStreamConfiguration(
        logicalSize: window.frame.size,
        captureScale: captureScale,
        fps: fps,
        maxDimension: maxDimension,
        ignoreWindowShadows: true
    )
}

func captureOnDemand(
    filter: SCContentFilter,
    logicalSize: CGSize,
    captureScale: Double,
    sequence: UInt64,
    maxDimension: Int? = nil,
    ignoreWindowShadows: Bool = true
) async throws -> CapturedFrame {
    let started = DispatchTime.now().uptimeNanoseconds
    let config = makeStreamConfiguration(
        logicalSize: logicalSize,
        captureScale: captureScale,
        maxDimension: maxDimension,
        ignoreWindowShadows: ignoreWindowShadows
    )
    let image = try await SCScreenshotManager.captureImage(
        contentFilter: filter,
        configuration: config
    )
    let finished = DispatchTime.now().uptimeNanoseconds
    let elapsedMs = Double(finished - started) / 1_000_000.0
    return CapturedFrame(
        image: image,
        sequence: sequence,
        captureDurationMs: elapsedMs,
        capturedAtNs: finished
    )
}

func captureOnDemand(
    window: SCWindow,
    captureScale: Double,
    sequence: UInt64,
    maxDimension: Int? = nil
) async throws -> CapturedFrame {
    try await captureOnDemand(
        filter: SCContentFilter(desktopIndependentWindow: window),
        logicalSize: window.frame.size,
        captureScale: captureScale,
        sequence: sequence,
        maxDimension: maxDimension,
        ignoreWindowShadows: true
    )
}

/// Maintains a single warm SCStream (window or full display), retaining only a
/// zero-copy CVPixelBuffer reference until a caller requests a materialized CGImage.
final class WarmWindowStream: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    private struct Waiter {
        let id: UUID
        let afterSequence: UInt64
        let continuation: CheckedContinuation<CapturedFrame, Error>
    }

    private struct Slot {
        var pixelBuffer: SendablePixelBuffer?
        var cachedImage: CGImage?
        var cachedImageSequence: UInt64 = 0
        var sequence: UInt64 = 0
        var capturedAtNs: UInt64 = 0
        var stopped: Bool = false
        var waiters: [Waiter] = []
    }

    private let queue = DispatchQueue(label: "org.opengigantic.hachi.vision.stream", qos: .userInteractive)
    private let slot = OSAllocatedUnfairLock(initialState: Slot())
    private var stream: SCStream?
    private let filter: SCContentFilter
    private let logicalSize: CGSize
    private let captureScale: Double
    private let maxDimension: Int?
    private let ignoreWindowShadows: Bool

    init(
        filter: SCContentFilter,
        logicalSize: CGSize,
        captureScale: Double,
        maxDimension: Int? = nil,
        ignoreWindowShadows: Bool = true
    ) {
        self.filter = filter
        self.logicalSize = logicalSize
        self.captureScale = captureScale
        self.maxDimension = maxDimension
        self.ignoreWindowShadows = ignoreWindowShadows
        super.init()
    }

    convenience init(window: SCWindow, captureScale: Double, maxDimension: Int? = nil) {
        self.init(
            filter: SCContentFilter(desktopIndependentWindow: window),
            logicalSize: window.frame.size,
            captureScale: captureScale,
            maxDimension: maxDimension,
            ignoreWindowShadows: true
        )
    }

    func start() async throws {
        let config = makeStreamConfiguration(
            logicalSize: logicalSize,
            captureScale: captureScale,
            fps: 30,
            maxDimension: maxDimension,
            ignoreWindowShadows: ignoreWindowShadows
        )
        let stream = SCStream(filter: filter, configuration: config, delegate: self)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        try await stream.startCapture()
        self.stream = stream
        _ = try await waitForFrame(afterSequence: 0, timeoutMs: 2_000)
    }

    func stream(_ stream: SCStream, didStopWithError error: any Error) {
        let pending = slot.withLock { state -> [Waiter] in
            state.stopped = true
            state.pixelBuffer = nil
            state.cachedImage = nil
            let out = state.waiters
            state.waiters.removeAll()
            return out
        }
        for waiter in pending {
            waiter.continuation.resume(throwing: CaptureError.streamTimeout)
        }
    }

    func stop() async {
        let pending = slot.withLock { state -> [Waiter] in
            state.stopped = true
            let out = state.waiters
            state.waiters.removeAll()
            return out
        }
        for waiter in pending {
            waiter.continuation.resume(throwing: CaptureError.streamTimeout)
        }
        guard let active = stream else { return }
        stream = nil
        try? await active.stopCapture()
    }

    func stream(
        _ stream: SCStream,
        didOutputSampleBuffer sampleBuffer: CMSampleBuffer,
        of outputType: SCStreamOutputType
    ) {
        guard outputType == .screen,
              let pixelBuffer = extractCompletePixelBuffer(from: sampleBuffer)
        else { return }
        let now = DispatchTime.now().uptimeNanoseconds
        let (seq, readyWaiters) = slot.withLock { state -> (UInt64, [Waiter]) in
            state.pixelBuffer = pixelBuffer
            state.cachedImage = nil
            state.sequence &+= 1
            state.capturedAtNs = now
            var ready: [Waiter] = []
            var remaining: [Waiter] = []
            for waiter in state.waiters {
                if state.sequence > waiter.afterSequence {
                    ready.append(waiter)
                } else {
                    remaining.append(waiter)
                }
            }
            state.waiters = remaining
            return (state.sequence, ready)
        }
        guard !readyWaiters.isEmpty else { return }
        guard let image = materializeImage(forSequence: seq, fallbackBuffer: pixelBuffer) else {
            for waiter in readyWaiters {
                waiter.continuation.resume(throwing: CaptureError.imageConversionFailed)
            }
            return
        }
        let finished = DispatchTime.now().uptimeNanoseconds
        let frame = CapturedFrame(
            image: image,
            sequence: seq,
            captureDurationMs: Double(finished - now) / 1_000_000.0,
            capturedAtNs: now
        )
        for waiter in readyWaiters {
            waiter.continuation.resume(returning: frame)
        }
    }

    private func materializeImage(forSequence seq: UInt64, fallbackBuffer: SendablePixelBuffer) -> CGImage? {
        if let existing = slot.withLock({ state -> CGImage? in
            state.cachedImageSequence == seq ? state.cachedImage : nil
        }) {
            return existing
        }
        guard let built = cgImage(from: fallbackBuffer.value) else { return nil }
        slot.withLock { state in
            if state.sequence == seq {
                state.cachedImage = built
                state.cachedImageSequence = seq
            }
        }
        return built
    }

    func latestFrame() throws -> CapturedFrame {
        let started = DispatchTime.now().uptimeNanoseconds
        let snapshot = slot.withLock { state -> (Bool, SendablePixelBuffer?, CGImage?, UInt64, UInt64) in
            let cached = state.cachedImageSequence == state.sequence ? state.cachedImage : nil
            return (state.stopped, state.pixelBuffer, cached, state.sequence, state.capturedAtNs)
        }
        guard !snapshot.0, let pixelBuffer = snapshot.1 else {
            throw CaptureError.streamTimeout
        }
        let image: CGImage
        if let cached = snapshot.2 {
            image = cached
        } else {
            guard let built = materializeImage(forSequence: snapshot.3, fallbackBuffer: pixelBuffer) else {
                throw CaptureError.imageConversionFailed
            }
            image = built
        }
        let finished = DispatchTime.now().uptimeNanoseconds
        return CapturedFrame(
            image: image,
            sequence: snapshot.3,
            captureDurationMs: Double(finished - started) / 1_000_000.0,
            capturedAtNs: snapshot.4
        )
    }

    func waitForFrame(afterSequence: UInt64, timeoutMs: UInt64 = 500) async throws -> CapturedFrame {
        let started = DispatchTime.now().uptimeNanoseconds
        let immediate = slot.withLock { state -> (Bool, SendablePixelBuffer?, CGImage?, UInt64, UInt64)? in
            if state.stopped {
                return (true, nil, nil, state.sequence, state.capturedAtNs)
            }
            if let buf = state.pixelBuffer, state.sequence > afterSequence {
                let cached = state.cachedImageSequence == state.sequence ? state.cachedImage : nil
                return (false, buf, cached, state.sequence, state.capturedAtNs)
            }
            return nil
        }
        if let snap = immediate {
            if snap.0 { throw CaptureError.streamTimeout }
            guard let buf = snap.1 else { throw CaptureError.streamTimeout }
            let image: CGImage
            if let cached = snap.2 {
                image = cached
            } else if let built = materializeImage(forSequence: snap.3, fallbackBuffer: buf) {
                image = built
            } else {
                throw CaptureError.imageConversionFailed
            }
            let finished = DispatchTime.now().uptimeNanoseconds
            return CapturedFrame(
                image: image,
                sequence: snap.3,
                captureDurationMs: Double(finished - started) / 1_000_000.0,
                capturedAtNs: snap.4
            )
        }

        let waiterID = UUID()
        return try await withCheckedThrowingContinuation { continuation in
            let alreadyReady = slot.withLock { state -> (Bool, SendablePixelBuffer?, UInt64, UInt64)? in
                if state.stopped {
                    return (true, nil, state.sequence, state.capturedAtNs)
                }
                if let buf = state.pixelBuffer, state.sequence > afterSequence {
                    return (false, buf, state.sequence, state.capturedAtNs)
                }
                state.waiters.append(
                    Waiter(id: waiterID, afterSequence: afterSequence, continuation: continuation)
                )
                return nil
            }
            if let snap = alreadyReady {
                if snap.0 {
                    continuation.resume(throwing: CaptureError.streamTimeout)
                    return
                }
                guard let buf = snap.1,
                      let image = materializeImage(forSequence: snap.2, fallbackBuffer: buf)
                else {
                    continuation.resume(throwing: CaptureError.imageConversionFailed)
                    return
                }
                let finished = DispatchTime.now().uptimeNanoseconds
                continuation.resume(
                    returning: CapturedFrame(
                        image: image,
                        sequence: snap.2,
                        captureDurationMs: Double(finished - started) / 1_000_000.0,
                        capturedAtNs: snap.3
                    )
                )
                return
            }

            let delayNs = timeoutMs * 1_000_000
            queue.asyncAfter(deadline: .now() + .nanoseconds(Int(delayNs))) { [weak self] in
                guard let self else { return }
                let timedOut = self.slot.withLock { state -> Waiter? in
                    guard let idx = state.waiters.firstIndex(where: { $0.id == waiterID }) else {
                        return nil
                    }
                    return state.waiters.remove(at: idx)
                }
                timedOut?.continuation.resume(throwing: CaptureError.streamTimeout)
            }
        }
    }
}

func writeImage(
    _ image: CGImage,
    to url: URL,
    format: ImageFormat = .png,
    jpegQuality: Double = 0.80
) throws -> EncodedImageStats {
    let started = DispatchTime.now().uptimeNanoseconds
    guard let destination = CGImageDestinationCreateWithURL(
        url as CFURL,
        format.utTypeIdentifier as CFString,
        1,
        nil
    ) else {
        throw CaptureError.pngEncodeFailed
    }
    var props: [CFString: Any]?
    if format == .jpeg {
        props = [kCGImageDestinationLossyCompressionQuality: max(0.1, min(1.0, jpegQuality))]
    }
    CGImageDestinationAddImage(destination, image, props as CFDictionary?)
    guard CGImageDestinationFinalize(destination) else {
        throw CaptureError.pngEncodeFailed
    }
    let finished = DispatchTime.now().uptimeNanoseconds
    let attrs = try? FileManager.default.attributesOfItem(atPath: url.path)
    let bytes = (attrs?[.size] as? NSNumber)?.intValue ?? 0
    return EncodedImageStats(
        encodeMs: Double(finished - started) / 1_000_000.0,
        byteCount: bytes
    )
}

func writePNG(_ image: CGImage, to url: URL) throws -> Double {
    try writeImage(image, to: url, format: .png).encodeMs
}

/// Extract an RGBA patch centered at (centerX, centerY) in picture pixels.
func extractPatch(
    from image: CGImage,
    centerX: Int,
    centerY: Int,
    radius: Int = 20
) -> [UInt8]? {
    let side = radius * 2 + 1
    let minX = max(0, min(image.width - side, centerX - radius))
    let minY = max(0, min(image.height - side, centerY - radius))
    let cropRect = CGRect(x: minX, y: minY, width: min(side, image.width), height: min(side, image.height))
    guard let cropped = image.cropping(to: cropRect) else { return nil }
    let w = cropped.width
    let h = cropped.height
    var bytes = [UInt8](repeating: 0, count: w * h * 4)
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let bitmapInfo = CGBitmapInfo.byteOrder32Big.rawValue
        | CGImageAlphaInfo.premultipliedLast.rawValue
    guard let ctx = CGContext(
        data: &bytes,
        width: w,
        height: h,
        bitsPerComponent: 8,
        bytesPerRow: w * 4,
        space: colorSpace,
        bitmapInfo: bitmapInfo
    ) else {
        return nil
    }
    ctx.draw(cropped, in: CGRect(x: 0, y: 0, width: w, height: h))
    return bytes
}

func normalizedMeanAbsDiff(_ lhs: [UInt8], _ rhs: [UInt8]) -> Double {
    guard lhs.count == rhs.count, !lhs.isEmpty else { return 1.0 }
    var total: UInt64 = 0
    for idx in 0..<lhs.count {
        total += UInt64(abs(Int(lhs[idx]) - Int(rhs[idx])))
    }
    return Double(total) / (Double(lhs.count) * 255.0)
}
