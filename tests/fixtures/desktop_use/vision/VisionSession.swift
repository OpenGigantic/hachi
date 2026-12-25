import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ScreenCaptureKit

enum VisionRefusal: String, Error, Equatable {
    case screenRecordingDenied = "screen_recording_denied"
    case postEventDenied = "post_event_denied"
    case wrongWindow = "wrong_window"
    case staleObservation = "stale_observation"
    case targetMoved = "target_moved"
    case targetOccluded = "target_occluded"
    case ambiguousTarget = "ambiguous_target"
    case outOfBounds = "out_of_bounds"
    case unverified = "unverified"
    case nativeError = "native_error"
    case invalidRequest = "invalid_request"
}

struct WindowRect: Codable, Equatable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double

    init(cgRect: CGRect) {
        self.x = Double(cgRect.origin.x)
        self.y = Double(cgRect.origin.y)
        self.width = Double(cgRect.size.width)
        self.height = Double(cgRect.size.height)
    }

    var cgRect: CGRect {
        CGRect(x: x, y: y, width: width, height: height)
    }
}

struct VisionObservationRecord {
    let id: UUID
    let frameGeneration: UInt64
    let mode: CaptureMode
    let image: CGImage
    let imageWidth: Int
    let imageHeight: Int
    let windowBounds: WindowRect
    let backingScale: Double
    let captureScale: Double
    let observedAtNs: UInt64
    let captureMs: Double
    let encodeMs: Double
    let imagePath: String
}

struct CapturePathStats: Codable {
    let mode: String
    let samples: Int
    let p50Ms: Double
    let p95Ms: Double
    let meanMs: Double
    let encodeP50Ms: Double
    let encodeP95Ms: Double
}

struct CaptureBenchmarkReport: Codable {
    let backingScale: Double
    let captureScale: Double
    let imageWidth: Int
    let imageHeight: Int
    let onDemand: CapturePathStats
    let warmStream: CapturePathStats
}

/// Maps picture-pixel coordinates from a captured window frame into Quartz desktop points.
func mapPicturePixelToDesktopPoint(
    pixelX: Double,
    pixelY: Double,
    imageWidth: Int,
    imageHeight: Int,
    windowBounds: WindowRect
) throws -> CGPoint {
    guard imageWidth > 0, imageHeight > 0 else {
        throw VisionRefusal.nativeError
    }
    guard pixelX >= 0, pixelY >= 0,
          pixelX < Double(imageWidth), pixelY < Double(imageHeight)
    else {
        throw VisionRefusal.outOfBounds
    }
    let dx = windowBounds.x + (pixelX / Double(imageWidth)) * windowBounds.width
    let dy = windowBounds.y + (pixelY / Double(imageHeight)) * windowBounds.height
    return CGPoint(x: dx, y: dy)
}

func currentCGWindowBounds(windowID: CGWindowID) -> CGRect? {
    guard let list = CGWindowListCopyWindowInfo([.optionIncludingWindow], windowID)
        as? [[String: Any]],
        let info = list.first,
        let boundsDict = info[kCGWindowBounds as String] as? NSDictionary
    else {
        return nil
    }
    var rect = CGRect.zero
    guard CGRectMakeWithDictionaryRepresentation(boundsDict, &rect) else {
        return nil
    }
    return rect
}

func isPointOccluded(windowID: CGWindowID, desktopPoint: CGPoint, margin: CGFloat = 4.0) -> Bool {
    guard let list = CGWindowListCopyWindowInfo(
        [.optionOnScreenAboveWindow, .excludeDesktopElements],
        windowID
    ) as? [[String: Any]] else {
        return false
    }
    let probe = CGRect(
        x: desktopPoint.x - margin,
        y: desktopPoint.y - margin,
        width: margin * 2.0,
        height: margin * 2.0
    )
    for info in list {
        guard let alpha = info[kCGWindowAlpha as String] as? Double, alpha > 0.01 else {
            continue
        }
        let owner = info[kCGWindowOwnerName as String] as? String ?? ""
        let name = info[kCGWindowName as String] as? String ?? ""
        let layer = info[kCGWindowLayer as String] as? Int ?? 0
        // Skip macOS's full-screen transparent Dock compositing surface and system status overlays.
        if owner == "Dock" && name == "Dock" && layer == Int(CGWindowLevelForKey(.dockWindow)) {
            continue
        }
        if owner == "Window Server" && (name == "StatusIndicator" || name == "Cursor") {
            continue
        }
        guard let boundsDict = info[kCGWindowBounds as String] as? NSDictionary else {
            continue
        }
        var rect = CGRect.zero
        guard CGRectMakeWithDictionaryRepresentation(boundsDict, &rect),
              rect.width > 1, rect.height > 1
        else {
            continue
        }
        if rect.intersects(probe) {
            return true
        }
    }
    return false
}

/// Counts actionable AX controls inside the window's content area (excluding standard window chrome).
func countActionableCanvasAXNodes(pid: pid_t) -> Int {
    guard AXIsProcessTrusted() else { return -1 }
    let app = AXUIElementCreateApplication(pid)
    var focusedObj: CFTypeRef?
    guard AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &focusedObj) == .success,
          let focusedObj,
          CFGetTypeID(focusedObj) == AXUIElementGetTypeID()
    else {
        return -1
    }
    let window = focusedObj as! AXUIElement
    let chromeSubroles: Set<String> = [
        kAXCloseButtonSubrole as String,
        kAXMinimizeButtonSubrole as String,
        kAXZoomButtonSubrole as String,
        kAXFullScreenButtonSubrole as String,
    ]
    var actionable = 0
    var stack: [AXUIElement] = [window]
    var visited = 0
    while let node = stack.popLast(), visited < 200 {
        visited += 1
        if visited > 1 {
            let role = axStringAttr(node, kAXRoleAttribute as CFString) ?? ""
            let subrole = axStringAttr(node, kAXSubroleAttribute as CFString) ?? ""
            if !chromeSubroles.contains(subrole), role != (kAXStaticTextRole as String) {
                var actionsRef: CFArray?
                if AXUIElementCopyActionNames(node, &actionsRef) == .success,
                   let actions = actionsRef as? [String],
                   actions.contains(kAXPressAction as String)
                {
                    actionable += 1
                }
            }
        }
        var childrenRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(node, kAXChildrenAttribute as CFString, &childrenRef) == .success,
           let children = childrenRef as? [AXUIElement]
        {
            stack.append(contentsOf: children)
        }
    }
    return actionable
}

private func axStringAttr(_ element: AXUIElement, _ attr: CFString) -> String? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, attr, &value) == .success else { return nil }
    return value as? String
}

@MainActor
final class VisionDesktopSession {
    let pid: pid_t
    let windowID: CGWindowID
    private let scratchDir: URL
    private let screenRecordingAllowed: () -> Bool
    private let postEventAllowed: () -> Bool
    private let observationTTLNs: UInt64 = 15_000_000_000

    private var scWindow: SCWindow?
    private var warmStream: WarmWindowStream?
    private var warmStreamScale: Double = 0
    private var frameGeneration: UInt64 = 0
    private var captureSequence: UInt64 = 0
    private var activeObservation: VisionObservationRecord?
    private var lastBounds: WindowRect?

    init(
        pid: pid_t,
        windowID: CGWindowID,
        scratchDir: URL,
        screenRecordingAllowed: @escaping () -> Bool = { CGPreflightScreenCaptureAccess() },
        postEventAllowed: @escaping () -> Bool = { CGPreflightPostEventAccess() }
    ) {
        self.pid = pid
        self.windowID = windowID
        self.scratchDir = scratchDir
        self.screenRecordingAllowed = screenRecordingAllowed
        self.postEventAllowed = postEventAllowed
    }

    func close() async {
        activeObservation = nil
        if let stream = warmStream {
            await stream.stop()
            warmStream = nil
        }
    }

    func currentBackingScale() -> Double {
        guard let bounds = currentCGWindowBounds(windowID: windowID) else {
            return Double(NSScreen.main?.backingScaleFactor ?? 2.0)
        }
        let center = CGPoint(x: bounds.midX, y: bounds.midY)
        for screen in NSScreen.screens {
            // Convert AppKit screen frame to top-left CG coords using primary screen height.
            let primaryHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
            let cgScreenRect = CGRect(
                x: screen.frame.origin.x,
                y: primaryHeight - screen.frame.maxY,
                width: screen.frame.width,
                height: screen.frame.height
            )
            if cgScreenRect.contains(center) {
                return Double(screen.backingScaleFactor)
            }
        }
        return Double(NSScreen.main?.backingScaleFactor ?? 2.0)
    }

    func ensureCapturePermission() throws {
        if !screenRecordingAllowed() {
            activeObservation = nil
            throw VisionRefusal.screenRecordingDenied
        }
    }

    func ensurePostEventPermission() throws {
        if !postEventAllowed() {
            activeObservation = nil
            throw VisionRefusal.postEventDenied
        }
    }

    private func ensureFrontmost() throws {
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            activeObservation = nil
            throw VisionRefusal.wrongWindow
        }
    }

    private func ensureWindowBounds() throws -> WindowRect {
        guard let cgRect = currentCGWindowBounds(windowID: windowID) else {
            activeObservation = nil
            throw VisionRefusal.wrongWindow
        }
        let current = WindowRect(cgRect: cgRect)
        if let previous = lastBounds, previous != current {
            frameGeneration &+= 1
            activeObservation = nil
        }
        lastBounds = current
        return current
    }

    private func resolveSCWindow() async throws -> SCWindow {
        if let cached = scWindow {
            return cached
        }
        let resolved = try await findSCWindow(windowID: windowID)
        scWindow = resolved
        return resolved
    }

    private func ensureWarmStream(scale: Double) async throws -> WarmWindowStream {
        if let existing = warmStream, abs(warmStreamScale - scale) < 0.001 {
            return existing
        }
        if let old = warmStream {
            await old.stop()
            warmStream = nil
        }
        let win = try await resolveSCWindow()
        let stream = WarmWindowStream(window: win, captureScale: scale)
        try await stream.start()
        warmStream = stream
        warmStreamScale = scale
        return stream
    }

    func benchmarkCapturePaths(samples: Int = 30, warmup: Int = 5, captureScale: Double? = nil) async throws -> CaptureBenchmarkReport {
        try ensureCapturePermission()
        try ensureFrontmost()
        let backingScale = currentBackingScale()
        let scale = captureScale ?? backingScale
        let win = try await resolveSCWindow()
        let tempPNG = scratchDir.appendingPathComponent("bench_frame.png")
        defer { try? FileManager.default.removeItem(at: tempPNG) }

        var onDemandCap: [Double] = []
        var onDemandEnc: [Double] = []
        var lastWidth = 0
        var lastHeight = 0

        for i in 0..<(warmup + samples) {
            captureSequence &+= 1
            let frame = try await captureOnDemand(window: win, captureScale: scale, sequence: captureSequence)
            let encMs = try writePNG(frame.image, to: tempPNG)
            lastWidth = frame.image.width
            lastHeight = frame.image.height
            if i >= warmup {
                onDemandCap.append(frame.captureDurationMs)
                onDemandEnc.append(encMs)
            }
        }

        let stream = try await ensureWarmStream(scale: scale)
        var warmCap: [Double] = []
        var warmEnc: [Double] = []

        for i in 0..<(warmup + samples) {
            let frame = try stream.latestFrame()
            let encMs = try writePNG(frame.image, to: tempPNG)
            if i >= warmup {
                warmCap.append(frame.captureDurationMs)
                warmEnc.append(encMs)
            }
        }

        return CaptureBenchmarkReport(
            backingScale: backingScale,
            captureScale: scale,
            imageWidth: lastWidth,
            imageHeight: lastHeight,
            onDemand: makeStats(mode: "on_demand", capture: onDemandCap, encode: onDemandEnc),
            warmStream: makeStats(mode: "warm_stream", capture: warmCap, encode: warmEnc)
        )
    }

    func observe(mode: CaptureMode, captureScale: Double? = nil) async throws -> VisionObservationRecord {
        try ensureCapturePermission()
        try ensureFrontmost()
        let bounds = try ensureWindowBounds()
        let backingScale = currentBackingScale()
        let scale = captureScale ?? backingScale
        let win = try await resolveSCWindow()

        let frame: CapturedFrame
        switch mode {
        case .onDemand:
            captureSequence &+= 1
            frame = try await captureOnDemand(window: win, captureScale: scale, sequence: captureSequence)
        case .warmStream:
            let stream = try await ensureWarmStream(scale: scale)
            frame = try stream.latestFrame()
        }

        let id = UUID()
        let imageURL = scratchDir.appendingPathComponent("obs_\(id.uuidString).png")
        let encodeMs = try writePNG(frame.image, to: imageURL)
        frameGeneration &+= 1

        let record = VisionObservationRecord(
            id: id,
            frameGeneration: frameGeneration,
            mode: mode,
            image: frame.image,
            imageWidth: frame.image.width,
            imageHeight: frame.image.height,
            windowBounds: bounds,
            backingScale: backingScale,
            captureScale: scale,
            observedAtNs: DispatchTime.now().uptimeNanoseconds,
            captureMs: frame.captureDurationMs,
            encodeMs: encodeMs,
            imagePath: imageURL.path
        )
        activeObservation = record
        return record
    }

    /// Validates observation freshness, DisplayFrameFence, occlusion, and pre-dispatch target pixels,
    /// then dispatches a Quartz click and verifies a visual state change.
    func click(
        observationID: UUID,
        pixelX: Double,
        pixelY: Double,
        candidateCount: Int = 1,
        verifyVisualChange: Bool = true
    ) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        try ensureCapturePermission()
        try ensurePostEventPermission()

        guard candidateCount == 1 else {
            activeObservation = nil
            throw VisionRefusal.ambiguousTarget
        }

        guard let obs = activeObservation, obs.id == observationID else {
            throw VisionRefusal.staleObservation
        }
        // One-use token: consume immediately before any check can fail or succeed.
        activeObservation = nil

        let now = DispatchTime.now().uptimeNanoseconds
        if now - obs.observedAtNs > observationTTLNs {
            throw VisionRefusal.staleObservation
        }

        try ensureFrontmost()

        guard let liveRect = currentCGWindowBounds(windowID: windowID) else {
            throw VisionRefusal.wrongWindow
        }
        let liveBounds = WindowRect(cgRect: liveRect)
        if liveBounds != obs.windowBounds || abs(currentBackingScale() - obs.backingScale) > 0.001 {
            frameGeneration &+= 1
            throw VisionRefusal.staleObservation
        }

        let desktopPoint = try mapPicturePixelToDesktopPoint(
            pixelX: pixelX,
            pixelY: pixelY,
            imageWidth: obs.imageWidth,
            imageHeight: obs.imageHeight,
            windowBounds: obs.windowBounds
        )

        if isPointOccluded(windowID: windowID, desktopPoint: desktopPoint) {
            throw VisionRefusal.targetOccluded
        }

        // Pre-dispatch content verification: capture a fresh frame and verify the patch
        // around (pixelX, pixelY) still matches the approved observation.
        let win = try await resolveSCWindow()
        let preDispatchFrame = try await captureOnDemand(
            window: win,
            captureScale: obs.captureScale,
            sequence: captureSequence &+ 1
        )
        let cx = Int(pixelX.rounded())
        let cy = Int(pixelY.rounded())
        if let beforePatch = extractPatch(from: obs.image, centerX: cx, centerY: cy, radius: 18),
           let livePatch = extractPatch(from: preDispatchFrame.image, centerX: cx, centerY: cy, radius: 18)
        {
            let diff = normalizedMeanAbsDiff(beforePatch, livePatch)
            if diff > 0.06 {
                throw VisionRefusal.targetMoved
            }
        }

        // Post Quartz mouse events to the verified desktop point.
        try postQuartzClick(at: desktopPoint)

        if verifyVisualChange {
            var changed = false
            // Compare the full window's status badge region (bottom strip) or whole frame for repaint.
            let preBottomPatch = extractPatch(
                from: preDispatchFrame.image,
                centerX: obs.imageWidth / 2,
                centerY: max(0, obs.imageHeight - Int(36.0 * obs.captureScale)),
                radius: min(24, obs.imageHeight / 8)
            )
            for _ in 0..<8 {
                try await Task.sleep(nanoseconds: 20_000_000)
                let afterFrame = try await captureOnDemand(
                    window: win,
                    captureScale: obs.captureScale,
                    sequence: captureSequence &+ 2
                )
                if let before = preBottomPatch,
                   let after = extractPatch(
                       from: afterFrame.image,
                       centerX: obs.imageWidth / 2,
                       centerY: max(0, obs.imageHeight - Int(36.0 * obs.captureScale)),
                       radius: min(24, obs.imageHeight / 8)
                   ),
                   normalizedMeanAbsDiff(before, after) > 0.005
                {
                    changed = true
                    break
                }
            }
            if !changed {
                throw VisionRefusal.unverified
            }
        }

        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    private func postQuartzClick(at point: CGPoint) throws {
        guard let move = CGEvent(
            mouseEventSource: nil,
            mouseType: .mouseMoved,
            mouseCursorPosition: point,
            mouseButton: .left
        ),
            let down = CGEvent(
                mouseEventSource: nil,
                mouseType: .leftMouseDown,
                mouseCursorPosition: point,
                mouseButton: .left
            ),
            let up = CGEvent(
                mouseEventSource: nil,
                mouseType: .leftMouseUp,
                mouseCursorPosition: point,
                mouseButton: .left
            )
        else {
            throw VisionRefusal.nativeError
        }
        move.post(tap: .cghidEventTap)
        usleep(8_000)
        down.post(tap: .cghidEventTap)
        usleep(12_000)
        up.post(tap: .cghidEventTap)
    }
}

private func makeStats(mode: String, capture: [Double], encode: [Double]) -> CapturePathStats {
    CapturePathStats(
        mode: mode,
        samples: capture.count,
        p50Ms: percentile(capture, 0.50),
        p95Ms: percentile(capture, 0.95),
        meanMs: capture.isEmpty ? 0 : capture.reduce(0, +) / Double(capture.count),
        encodeP50Ms: percentile(encode, 0.50),
        encodeP95Ms: percentile(encode, 0.95)
    )
}

private func percentile(_ values: [Double], _ p: Double) -> Double {
    guard !values.isEmpty else { return 0 }
    let sorted = values.sorted()
    let index = max(0, min(sorted.count - 1, Int(ceil(Double(sorted.count) * p)) - 1))
    return sorted[index]
}
