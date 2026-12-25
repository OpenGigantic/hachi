import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ScreenCaptureKit

enum VisionRefusal: String, Error, Equatable {
    case screenRecordingDenied = "screen_recording_denied"
    case postEventDenied = "post_event_denied"
    case secureInputActive = "secure_input_active"
    case userInterrupted = "user_interrupted"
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

    init(x: Double, y: Double, width: Double, height: Double) {
        self.x = x
        self.y = y
        self.width = width
        self.height = height
    }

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

struct WindowSummary: Codable, Equatable {
    let pid: Int32
    let windowId: UInt32
    let owner: String
    let title: String
    let bounds: WindowRect
}

struct DisplaySummary: Codable, Equatable {
    let displayId: UInt32
    let isMain: Bool
    let backingScale: Double
    let bounds: WindowRect
}

@MainActor
func listActiveDisplays() -> [DisplaySummary] {
    let mainID = CGMainDisplayID()
    let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
    var results: [DisplaySummary] = []
    for screen in NSScreen.screens {
        guard let num = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else {
            continue
        }
        let did = CGDirectDisplayID(num.uint32Value)
        let cgRect = CGRect(
            x: screen.frame.origin.x,
            y: primaryHeight - screen.frame.maxY,
            width: screen.frame.width,
            height: screen.frame.height
        )
        results.append(DisplaySummary(
            displayId: did,
            isMain: did == mainID,
            backingScale: Double(screen.backingScaleFactor),
            bounds: WindowRect(cgRect: cgRect)
        ))
    }
    return results
}

func listVisibleAppWindows(ownerContains: String? = nil) -> [WindowSummary] {
    guard let list = CGWindowListCopyWindowInfo(
        [.optionOnScreenOnly, .excludeDesktopElements],
        kCGNullWindowID
    ) as? [[String: Any]] else {
        return []
    }
    let selfPID = getpid()
    var results: [WindowSummary] = []
    for info in list {
        guard let layer = info[kCGWindowLayer as String] as? Int, layer == 0,
              let pid = info[kCGWindowOwnerPID as String] as? Int32, pid != selfPID,
              let wid = info[kCGWindowNumber as String] as? UInt32,
              let boundsDict = info[kCGWindowBounds as String] as? NSDictionary
        else { continue }
        let owner = info[kCGWindowOwnerName as String] as? String ?? ""
        if let filter = ownerContains, !filter.isEmpty,
           !owner.localizedCaseInsensitiveContains(filter)
        {
            continue
        }
        var rect = CGRect.zero
        guard CGRectMakeWithDictionaryRepresentation(boundsDict, &rect),
              rect.width >= 100, rect.height >= 100
        else { continue }
        let title = info[kCGWindowName as String] as? String ?? ""
        results.append(WindowSummary(
            pid: pid,
            windowId: wid,
            owner: owner,
            title: title,
            bounds: WindowRect(cgRect: rect)
        ))
    }
    return results
}

struct VisionObservationRecord {
    let id: UUID
    let frameGeneration: UInt64
    let scope: CaptureScope
    let displayID: CGDirectDisplayID?
    let mode: CaptureMode
    let imageFormat: ImageFormat
    let image: CGImage
    let imageWidth: Int
    let imageHeight: Int
    let imageBytes: Int
    let windowBounds: WindowRect
    let fenceBounds: WindowRect
    let isCropped: Bool
    let backingScale: Double
    let captureScale: Double
    let maxDimension: Int?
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
    let selfPID = getpid()
    for info in list {
        if let ownerPID = info[kCGWindowOwnerPID as String] as? Int32, ownerPID == selfPID {
            continue
        }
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
        // Skip sibling Hachi Desktop Helper overlay/orb processes (e.g. --speech-pipe orb).
        if owner == "Hachi Desktop Helper" {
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

/// Raises the specific window of a multi-window app matching `windowID`'s CG bounds (BB-362).
private func raiseAXWindowMatchingBounds(axApp: AXUIElement, windowID: CGWindowID) {
    guard let targetRect = currentCGWindowBounds(windowID: windowID) else { return }
    var windowsRef: CFTypeRef?
    guard AXUIElementCopyAttributeValue(axApp, kAXWindowsAttribute as CFString, &windowsRef) == .success,
          let axWindows = windowsRef as? [AXUIElement]
    else { return }
    for win in axWindows {
        var posRef: CFTypeRef?
        var sizeRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(win, kAXPositionAttribute as CFString, &posRef) == .success,
              AXUIElementCopyAttributeValue(win, kAXSizeAttribute as CFString, &sizeRef) == .success,
              let posVal = posRef, let sizeVal = sizeRef,
              CFGetTypeID(posVal) == AXValueGetTypeID(),
              CFGetTypeID(sizeVal) == AXValueGetTypeID()
        else { continue }
        var pt = CGPoint.zero
        var sz = CGSize.zero
        AXValueGetValue(posVal as! AXValue, .cgPoint, &pt)
        AXValueGetValue(sizeVal as! AXValue, .cgSize, &sz)
        if abs(pt.x - targetRect.origin.x) <= 4.0 &&
           abs(pt.y - targetRect.origin.y) <= 4.0 &&
           abs(sz.width - targetRect.width) <= 4.0 &&
           abs(sz.height - targetRect.height) <= 4.0
        {
            _ = AXUIElementSetAttributeValue(win, kAXMainAttribute as CFString, kCFBooleanTrue)
            _ = AXUIElementPerformAction(win, kAXRaiseAction as CFString)
            return
        }
    }
}

@MainActor
final class VisionDesktopSession {
    private(set) var pid: pid_t
    private(set) var windowID: CGWindowID
    private let scratchDir: URL
    private let screenRecordingAllowed: () -> Bool
    private let postEventAllowed: () -> Bool
    private let secureInputActive: () -> Bool
    private let observationTTLNs: UInt64 = 15_000_000_000
    let physicalMonitor: PhysicalInputMonitor
    let executor = StatefulQuartzExecutor()
    let overlay = VisionOverlayHUD()

    private var scWindow: SCWindow?
    private var warmStream: WarmWindowStream?
    private var warmStreamScope: CaptureScope = .window
    private var warmStreamDisplayID: CGDirectDisplayID?
    private var warmStreamDisplay: SCDisplay?
    private var warmStreamScale: Double = 0
    private var warmStreamMaxDim: Int?
    private var frameGeneration: UInt64 = 0
    private var captureSequence: UInt64 = 0
    private var activeObservation: VisionObservationRecord?
    private var lastBounds: WindowRect?

    init(
        pid: pid_t,
        windowID: CGWindowID,
        scratchDir: URL,
        screenRecordingAllowed: @escaping () -> Bool = { CGPreflightScreenCaptureAccess() },
        postEventAllowed: @escaping () -> Bool = { CGPreflightPostEventAccess() },
        secureInputActive: @escaping () -> Bool = { systemSecureInputEnabled() },
        physicalMonitor: PhysicalInputMonitor = PhysicalInputMonitor()
    ) {
        self.pid = pid
        self.windowID = windowID
        self.scratchDir = scratchDir
        self.screenRecordingAllowed = screenRecordingAllowed
        self.postEventAllowed = postEventAllowed
        self.secureInputActive = secureInputActive
        self.physicalMonitor = physicalMonitor
        self.executor.onSyntheticEvent = { [weak physicalMonitor] pt in
            physicalMonitor?.noteSyntheticEvent(at: pt)
        }
        self.executor.onCursorStep = { [weak overlay] pt in
            overlay?.moveJarvisCursor(toDesktopPoint: pt)
        }
    }

    func restoreUserCursor() {
        executor.restoreSavedUserCursor()
    }

    func startPhysicalMonitor() {
        physicalMonitor.start()
    }

    func enableOverlay(label: String = "Hachi Vision · Armed (Esc×2 to stop)") {
        overlay.enable(label: label)
    }

    /// Switches target app/window cleanly, invalidating any prior observation and bumping DisplayFrameFence.
    func switchTarget(pid newPID: pid_t, windowID newWindowID: CGWindowID) async throws {
        activeObservation = nil
        frameGeneration &+= 1
        lastBounds = nil
        scWindow = nil
        if let stream = warmStream {
            await stream.stop()
            warmStream = nil
            warmStreamDisplay = nil
            warmStreamDisplayID = nil
            warmStreamScale = 0
            warmStreamMaxDim = nil
        }
        guard let app = NSRunningApplication(processIdentifier: newPID) else {
            throw VisionRefusal.wrongWindow
        }
        app.activate()
        if AXIsProcessTrusted() {
            let axApp = AXUIElementCreateApplication(newPID)
            _ = AXUIElementSetAttributeValue(axApp, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
            raiseAXWindowMatchingBounds(axApp: axApp, windowID: newWindowID)
        }
        let deadline = DispatchTime.now().uptimeNanoseconds + 2_500_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if NSWorkspace.shared.frontmostApplication?.processIdentifier == newPID,
               currentCGWindowBounds(windowID: newWindowID) != nil
            {
                self.pid = newPID
                self.windowID = newWindowID
                return
            }
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        throw VisionRefusal.wrongWindow
    }

    func close() async {
        activeObservation = nil
        overlay.disable()
        physicalMonitor.stop()
        executor.releaseAll()
        executor.restoreSavedUserCursor()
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

    private func ensureWarmStream(scale: Double, maxDimension: Int? = nil) async throws -> WarmWindowStream {
        if let existing = warmStream,
           warmStreamScope == .window,
           abs(warmStreamScale - scale) < 0.001,
           warmStreamMaxDim == maxDimension
        {
            return existing
        }
        if let old = warmStream {
            await old.stop()
            warmStream = nil
        }
        let win = try await resolveSCWindow()
        let stream = WarmWindowStream(window: win, captureScale: scale, maxDimension: maxDimension)
        try await stream.start()
        warmStream = stream
        warmStreamScope = .window
        warmStreamDisplayID = nil
        warmStreamDisplay = nil
        warmStreamScale = scale
        warmStreamMaxDim = maxDimension
        return stream
    }

    private func ensureWarmDisplayStream(
        displayID: CGDirectDisplayID,
        scale: Double,
        maxDimension: Int?
    ) async throws -> (WarmWindowStream, SCDisplay) {
        if let existing = warmStream,
           let cachedDisplay = warmStreamDisplay,
           warmStreamScope == .display,
           warmStreamDisplayID == displayID,
           abs(warmStreamScale - scale) < 0.001,
           warmStreamMaxDim == maxDimension
        {
            return (existing, cachedDisplay)
        }
        let (display, filter) = try await makeDisplayFilter(displayID: displayID)
        if let old = warmStream {
            await old.stop()
            warmStream = nil
        }
        let stream = WarmWindowStream(
            filter: filter,
            logicalSize: display.frame.size,
            captureScale: scale,
            maxDimension: maxDimension,
            ignoreWindowShadows: false
        )
        try await stream.start()
        warmStream = stream
        warmStreamScope = .display
        warmStreamDisplayID = display.displayID
        warmStreamDisplay = display
        warmStreamScale = scale
        warmStreamMaxDim = maxDimension
        return (stream, display)
    }

    func observeDisplay(
        mode: CaptureMode,
        displayID: CGDirectDisplayID? = nil,
        captureScale: Double? = nil,
        imageFormat: ImageFormat = .jpeg,
        jpegQuality: Double = 0.80,
        maxDimension: Int? = 1440
    ) async throws -> VisionObservationRecord {
        try ensureCapturePermission()
        let targetID = displayID ?? CGMainDisplayID()
        let displays = listActiveDisplays()
        let summary = displays.first(where: { $0.displayId == targetID }) ?? displays.first
        let backingScale = summary?.backingScale ?? Double(NSScreen.main?.backingScaleFactor ?? 2.0)
        let scale = captureScale ?? min(backingScale, 1.5)

        let frame: CapturedFrame
        let resolvedDisplay: SCDisplay
        switch mode {
        case .onDemand:
            let (display, filter) = try await makeDisplayFilter(displayID: targetID)
            resolvedDisplay = display
            captureSequence &+= 1
            frame = try await captureOnDemand(
                filter: filter,
                logicalSize: display.frame.size,
                captureScale: scale,
                sequence: captureSequence,
                maxDimension: maxDimension,
                ignoreWindowShadows: false
            )
        case .warmStream:
            let (stream, display) = try await ensureWarmDisplayStream(
                displayID: targetID,
                scale: scale,
                maxDimension: maxDimension
            )
            resolvedDisplay = display
            frame = try stream.latestFrame()
        }

        let bounds = summary?.bounds ?? WindowRect(cgRect: resolvedDisplay.frame)
        let id = UUID()
        let imageURL = scratchDir.appendingPathComponent("disp_\(id.uuidString).\(imageFormat.fileExtension)")
        let encoded = try writeImage(frame.image, to: imageURL, format: imageFormat, jpegQuality: jpegQuality)
        frameGeneration &+= 1
        physicalMonitor.arm()

        let record = VisionObservationRecord(
            id: id,
            frameGeneration: frameGeneration,
            scope: .display,
            displayID: resolvedDisplay.displayID,
            mode: mode,
            imageFormat: imageFormat,
            image: frame.image,
            imageWidth: frame.image.width,
            imageHeight: frame.image.height,
            imageBytes: encoded.byteCount,
            windowBounds: bounds,
            fenceBounds: bounds,
            isCropped: false,
            backingScale: backingScale,
            captureScale: scale,
            maxDimension: maxDimension,
            observedAtNs: DispatchTime.now().uptimeNanoseconds,
            captureMs: frame.captureDurationMs,
            encodeMs: encoded.encodeMs,
            imagePath: imageURL.path
        )
        activeObservation = record
        return record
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

    func observe(
        mode: CaptureMode,
        captureScale: Double? = nil,
        imageFormat: ImageFormat = .png,
        jpegQuality: Double = 0.80,
        maxDimension: Int? = nil
    ) async throws -> VisionObservationRecord {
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
            frame = try await captureOnDemand(
                window: win,
                captureScale: scale,
                sequence: captureSequence,
                maxDimension: maxDimension
            )
        case .warmStream:
            let stream = try await ensureWarmStream(scale: scale, maxDimension: maxDimension)
            frame = try stream.latestFrame()
        }

        let id = UUID()
        let imageURL = scratchDir.appendingPathComponent("obs_\(id.uuidString).\(imageFormat.fileExtension)")
        let encoded = try writeImage(frame.image, to: imageURL, format: imageFormat, jpegQuality: jpegQuality)
        frameGeneration &+= 1
        physicalMonitor.arm()

        let record = VisionObservationRecord(
            id: id,
            frameGeneration: frameGeneration,
            scope: .window,
            displayID: nil,
            mode: mode,
            imageFormat: imageFormat,
            image: frame.image,
            imageWidth: frame.image.width,
            imageHeight: frame.image.height,
            imageBytes: encoded.byteCount,
            windowBounds: bounds,
            fenceBounds: bounds,
            isCropped: false,
            backingScale: backingScale,
            captureScale: scale,
            maxDimension: maxDimension,
            observedAtNs: DispatchTime.now().uptimeNanoseconds,
            captureMs: frame.captureDurationMs,
            encodeMs: encoded.encodeMs,
            imagePath: imageURL.path
        )
        activeObservation = record
        return record
    }

    /// Re-arms a fresh one-use observation token directly from the warm capture stream
    /// without encoding a JPEG or writing to disk (used between steps in action batches).
    func rearmObservation(
        scope: CaptureScope = .window,
        displayID: CGDirectDisplayID? = nil,
        captureScale: Double? = nil,
        maxDimension: Int? = nil
    ) async throws -> VisionObservationRecord {
        try ensureCapturePermission()
        if physicalMonitor.isInterrupted {
            activeObservation = nil
            executor.releaseAll()
            throw VisionRefusal.userInterrupted
        }
        let id = UUID()
        if scope == .display {
            let targetID = displayID ?? warmStreamDisplayID ?? CGMainDisplayID()
            let displays = listActiveDisplays()
            let summary = displays.first(where: { $0.displayId == targetID }) ?? displays.first
            let backingScale = summary?.backingScale ?? Double(NSScreen.main?.backingScaleFactor ?? 2.0)
            let scale = captureScale ?? (warmStreamScope == .display && warmStreamScale > 0 ? warmStreamScale : min(backingScale, 1.5))
            let resolvedMax = maxDimension ?? (warmStreamScope == .display ? warmStreamMaxDim : 1440)
            let (stream, display) = try await ensureWarmDisplayStream(
                displayID: targetID,
                scale: scale,
                maxDimension: resolvedMax
            )
            let frame = try stream.latestFrame()
            let bounds = summary?.bounds ?? WindowRect(cgRect: display.frame)
            frameGeneration &+= 1
            physicalMonitor.arm()
            let record = VisionObservationRecord(
                id: id,
                frameGeneration: frameGeneration,
                scope: .display,
                displayID: display.displayID,
                mode: .warmStream,
                imageFormat: .jpeg,
                image: frame.image,
                imageWidth: frame.image.width,
                imageHeight: frame.image.height,
                imageBytes: 0,
                windowBounds: bounds,
                fenceBounds: bounds,
                isCropped: false,
                backingScale: backingScale,
                captureScale: scale,
                maxDimension: resolvedMax,
                observedAtNs: DispatchTime.now().uptimeNanoseconds,
                captureMs: frame.captureDurationMs,
                encodeMs: 0.0,
                imagePath: ""
            )
            activeObservation = record
            return record
        }

        try ensureFrontmost()
        let bounds = try ensureWindowBounds()
        let backingScale = currentBackingScale()
        let scale = captureScale ?? (warmStreamScope == .window && warmStreamScale > 0 ? warmStreamScale : backingScale)
        let resolvedMax = maxDimension ?? (warmStreamScope == .window ? warmStreamMaxDim : 1280)
        let stream = try await ensureWarmStream(scale: scale, maxDimension: resolvedMax)
        let frame = try stream.latestFrame()
        frameGeneration &+= 1
        physicalMonitor.arm()
        let record = VisionObservationRecord(
            id: id,
            frameGeneration: frameGeneration,
            scope: .window,
            displayID: nil,
            mode: .warmStream,
            imageFormat: .jpeg,
            image: frame.image,
            imageWidth: frame.image.width,
            imageHeight: frame.image.height,
            imageBytes: 0,
            windowBounds: bounds,
            fenceBounds: bounds,
            isCropped: false,
            backingScale: backingScale,
            captureScale: scale,
            maxDimension: resolvedMax,
            observedAtNs: DispatchTime.now().uptimeNanoseconds,
            captureMs: frame.captureDurationMs,
            encodeMs: 0.0,
            imagePath: ""
        )
        activeObservation = record
        return record
    }

    private func consumeAndValidateObservation(_ observationID: UUID) throws -> VisionObservationRecord {
        try ensureCapturePermission()
        try ensurePostEventPermission()
        if physicalMonitor.isInterrupted {
            activeObservation = nil
            executor.releaseAll()
            throw VisionRefusal.userInterrupted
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
        if obs.scope == .display {
            let targetID = obs.displayID ?? CGMainDisplayID()
            guard let liveDisplay = listActiveDisplays().first(where: { $0.displayId == targetID }),
                  liveDisplay.bounds == obs.fenceBounds,
                  abs(liveDisplay.backingScale - obs.backingScale) <= 0.001
            else {
                frameGeneration &+= 1
                throw VisionRefusal.staleObservation
            }
            return obs
        }
        try ensureFrontmost()

        guard let liveRect = currentCGWindowBounds(windowID: windowID) else {
            throw VisionRefusal.wrongWindow
        }
        let liveBounds = WindowRect(cgRect: liveRect)
        if liveBounds != obs.fenceBounds || abs(currentBackingScale() - obs.backingScale) > 0.001 {
            frameGeneration &+= 1
            throw VisionRefusal.staleObservation
        }
        return obs
    }

    private func grabPreDispatchFrame(for obs: VisionObservationRecord) async throws -> (CapturedFrame, WarmWindowStream?) {
        if obs.mode == .warmStream,
           let stream = warmStream,
           warmStreamScope == obs.scope,
           abs(warmStreamScale - obs.captureScale) < 0.001
        {
            return (try stream.latestFrame(), stream)
        }
        if obs.scope == .display {
            let (display, filter) = try await makeDisplayFilter(displayID: obs.displayID ?? CGMainDisplayID())
            let frame = try await captureOnDemand(
                filter: filter,
                logicalSize: display.frame.size,
                captureScale: obs.captureScale,
                sequence: captureSequence &+ 1,
                maxDimension: obs.maxDimension,
                ignoreWindowShadows: false
            )
            return (frame, nil)
        }
        let win = try await resolveSCWindow()
        let frame = try await captureOnDemand(
            window: win,
            captureScale: obs.captureScale,
            sequence: captureSequence &+ 1,
            maxDimension: obs.maxDimension
        )
        return (frame, nil)
    }

    /// Validates observation freshness, DisplayFrameFence, occlusion, and pre-dispatch target pixels,
    /// then dispatches a Quartz click and optionally verifies a visual state change.
    func click(
        observationID: UUID,
        pixelX: Double,
        pixelY: Double,
        button: MouseButtonKind = .left,
        candidateCount: Int = 1,
        verifyVisualChange: Bool = true
    ) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        if candidateCount != 1 {
            activeObservation = nil
            throw VisionRefusal.ambiguousTarget
        }
        let obs = try consumeAndValidateObservation(observationID)

        let desktopPoint = try mapPicturePixelToDesktopPoint(
            pixelX: pixelX,
            pixelY: pixelY,
            imageWidth: obs.imageWidth,
            imageHeight: obs.imageHeight,
            windowBounds: obs.windowBounds
        )
        if obs.scope == .window && isPointOccluded(windowID: windowID, desktopPoint: desktopPoint) {
            throw VisionRefusal.targetOccluded
        }

        let (preDispatchFrame, activeWarmStream) = try await grabPreDispatchFrame(for: obs)
        let cx = Int(pixelX.rounded())
        let cy = Int(pixelY.rounded())
        if !obs.isCropped,
           let beforePatch = extractPatch(from: obs.image, centerX: cx, centerY: cy, radius: 18),
           let livePatch = extractPatch(from: preDispatchFrame.image, centerX: cx, centerY: cy, radius: 18)
        {
            let diff = normalizedMeanAbsDiff(beforePatch, livePatch)
            if diff > 0.12 {
                throw VisionRefusal.targetMoved
            }
        }

        overlay.flashClickReticle(atDesktopPoint: desktopPoint)
        try executor.click(at: desktopPoint, kind: button)

        if verifyVisualChange {
            var changed = false
            let preBottomPatch = extractPatch(
                from: preDispatchFrame.image,
                centerX: obs.imageWidth / 2,
                centerY: max(0, obs.imageHeight - Int(36.0 * obs.captureScale)),
                radius: min(24, obs.imageHeight / 8)
            )
            let preLocalPatch = extractPatch(
                from: preDispatchFrame.image,
                centerX: cx,
                centerY: cy,
                radius: 28
            )
            func didRepaint(_ afterImg: CGImage) -> Bool {
                if let before = preBottomPatch,
                   let after = extractPatch(
                       from: afterImg,
                       centerX: obs.imageWidth / 2,
                       centerY: max(0, obs.imageHeight - Int(36.0 * obs.captureScale)),
                       radius: min(24, obs.imageHeight / 8)
                   ),
                   normalizedMeanAbsDiff(before, after) > 0.005
                {
                    return true
                }
                if let before = preLocalPatch,
                   let after = extractPatch(from: afterImg, centerX: cx, centerY: cy, radius: 28),
                   normalizedMeanAbsDiff(before, after) > 0.005
                {
                    return true
                }
                return false
            }

            if let stream = activeWarmStream {
                var lastSeq = preDispatchFrame.sequence
                let deadline = DispatchTime.now().uptimeNanoseconds + 200_000_000
                while DispatchTime.now().uptimeNanoseconds < deadline {
                    if let afterFrame = try? await stream.waitForFrame(afterSequence: lastSeq, timeoutMs: 80) {
                        lastSeq = afterFrame.sequence
                        if didRepaint(afterFrame.image) {
                            changed = true
                            break
                        }
                    } else {
                        break
                    }
                }
            } else {
                let win = try await resolveSCWindow()
                for _ in 0..<8 {
                    try await Task.sleep(nanoseconds: 20_000_000)
                    let afterFrame = try await captureOnDemand(
                        window: win,
                        captureScale: obs.captureScale,
                        sequence: captureSequence &+ 2,
                        maxDimension: obs.maxDimension
                    )
                    if didRepaint(afterFrame.image) {
                        changed = true
                        break
                    }
                }
            }
            if !changed {
                throw VisionRefusal.unverified
            }
        }

        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    func drag(
        observationID: UUID,
        fromX: Double,
        fromY: Double,
        toX: Double,
        toY: Double,
        steps: Int = 10
    ) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        let obs = try consumeAndValidateObservation(observationID)
        let startPt = try mapPicturePixelToDesktopPoint(
            pixelX: fromX,
            pixelY: fromY,
            imageWidth: obs.imageWidth,
            imageHeight: obs.imageHeight,
            windowBounds: obs.windowBounds
        )
        let endPt = try mapPicturePixelToDesktopPoint(
            pixelX: toX,
            pixelY: toY,
            imageWidth: obs.imageWidth,
            imageHeight: obs.imageHeight,
            windowBounds: obs.windowBounds
        )
        if obs.scope == .window && isPointOccluded(windowID: windowID, desktopPoint: startPt) {
            throw VisionRefusal.targetOccluded
        }
        overlay.moveJarvisCursor(toDesktopPoint: startPt, badge: "Jarvis · drag")
        try executor.drag(from: startPt, to: endPt, steps: steps) { [physicalMonitor] in
            physicalMonitor.isInterrupted
        }
        overlay.moveJarvisCursor(toDesktopPoint: endPt, badge: "Jarvis")
        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    func scroll(
        observationID: UUID,
        pixelX: Double,
        pixelY: Double,
        deltaX: Int32,
        deltaY: Int32
    ) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        let obs = try consumeAndValidateObservation(observationID)
        let pt = try mapPicturePixelToDesktopPoint(
            pixelX: pixelX,
            pixelY: pixelY,
            imageWidth: obs.imageWidth,
            imageHeight: obs.imageHeight,
            windowBounds: obs.windowBounds
        )
        if obs.scope == .window && isPointOccluded(windowID: windowID, desktopPoint: pt) {
            throw VisionRefusal.targetOccluded
        }
        overlay.moveJarvisCursor(toDesktopPoint: pt, badge: "Jarvis · scroll")
        try executor.scroll(at: pt, deltaX: deltaX, deltaY: deltaY)
        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    func typeText(observationID: UUID, text: String) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        _ = try consumeAndValidateObservation(observationID)
        try executor.typeText(
            text,
            isSecureInput: secureInputActive,
            isInterrupted: { [physicalMonitor] in physicalMonitor.isInterrupted }
        )
        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    func pasteText(observationID: UUID, text: String) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        _ = try consumeAndValidateObservation(observationID)
        try executor.pasteText(
            text,
            isSecureInput: secureInputActive,
            isInterrupted: { [physicalMonitor] in physicalMonitor.isInterrupted }
        )
        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    func hotkey(observationID: UUID, combo: String) async throws -> Double {
        let started = DispatchTime.now().uptimeNanoseconds
        _ = try consumeAndValidateObservation(observationID)
        try executor.hotkey(
            combo,
            isSecureInput: secureInputActive,
            isInterrupted: { [physicalMonitor] in physicalMonitor.isInterrupted }
        )
        let finished = DispatchTime.now().uptimeNanoseconds
        return Double(finished - started) / 1_000_000.0
    }

    /// Launches or activates an approved macOS app by display name or bundle ID and switches target.
    func launchApp(appNameOrBundleID: String) async throws -> WindowSummary {
        let query = appNameOrBundleID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else {
            throw VisionRefusal.invalidRequest
        }
        // Check if already running with a visible layer-0 window first.
        let existing = listVisibleAppWindows(ownerContains: query)
        if let first = existing.first {
            try await switchTarget(pid: first.pid, windowID: CGWindowID(first.windowId))
            return first
        }
        let appURL = try resolveApplicationURL(query: query)
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        config.addsToRecentItems = false
        let running = try await NSWorkspace.shared.openApplication(at: appURL, configuration: config)
        let launchedPID = running.processIdentifier
        let deadline = DispatchTime.now().uptimeNanoseconds + 6_000_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if let win = listVisibleAppWindows(ownerContains: nil).first(where: { $0.pid == launchedPID }) {
                let wid = CGWindowID(win.windowId)
                try await switchTarget(pid: win.pid, windowID: wid)
                let settledBounds = await waitForStableWindowBounds(windowID: wid, timeoutMs: 650)
                return WindowSummary(
                    pid: win.pid,
                    windowId: win.windowId,
                    owner: win.owner,
                    title: win.title,
                    bounds: settledBounds ?? win.bounds
                )
            }
            try await Task.sleep(nanoseconds: 40_000_000)
        }
        throw VisionRefusal.wrongWindow
    }

    /// Waits until two consecutive bounds samples match so macOS open/resize animations
    /// do not trip DisplayFrameFence right after launch_app (BB-361).
    private func waitForStableWindowBounds(windowID: CGWindowID, timeoutMs: Int) async -> WindowRect? {
        let deadline = DispatchTime.now().uptimeNanoseconds + UInt64(timeoutMs) * 1_000_000
        var previous: WindowRect?
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if let rect = currentCGWindowBounds(windowID: windowID) {
                let current = WindowRect(cgRect: rect)
                if let prev = previous, prev == current {
                    return current
                }
                previous = current
            }
            try? await Task.sleep(nanoseconds: 85_000_000)
        }
        return previous
    }

    /// Captures a high-resolution native Retina crop of a sub-region in the active observation.
    /// Returns a fresh one-use observation whose `windowBounds` equals the cropped desktop rect
    /// so clicking `(px, py)` inside the crop maps directly to exact Quartz desktop points.
    func inspectRegion(
        observationID: UUID?,
        x: Double,
        y: Double,
        width: Double,
        height: Double,
        imageFormat: ImageFormat = .jpeg,
        jpegQuality: Double = 0.85
    ) async throws -> VisionObservationRecord {
        try ensureCapturePermission()
        guard width >= 16, height >= 16 else {
            throw VisionRefusal.invalidRequest
        }
        guard let base = activeObservation else {
            throw VisionRefusal.staleObservation
        }
        if let expectedID = observationID, base.id != expectedID {
            throw VisionRefusal.staleObservation
        }
        let clampedX = max(0.0, min(x, Double(base.imageWidth - 1)))
        let clampedY = max(0.0, min(y, Double(base.imageHeight - 1)))
        let clampedW = max(16.0, min(width, Double(base.imageWidth) - clampedX))
        let clampedH = max(16.0, min(height, Double(base.imageHeight) - clampedY))

        let normX = clampedX / Double(base.imageWidth)
        let normY = clampedY / Double(base.imageHeight)
        let normW = clampedW / Double(base.imageWidth)
        let normH = clampedH / Double(base.imageHeight)

        let fullFrame: CapturedFrame
        if base.scope == .display {
            let targetID = base.displayID ?? CGMainDisplayID()
            let (display, filter) = try await makeDisplayFilter(displayID: targetID)
            captureSequence &+= 1
            fullFrame = try await captureOnDemand(
                filter: filter,
                logicalSize: display.frame.size,
                captureScale: base.backingScale,
                sequence: captureSequence,
                maxDimension: nil,
                ignoreWindowShadows: false
            )
        } else {
            try ensureFrontmost()
            let win = try await resolveSCWindow()
            captureSequence &+= 1
            fullFrame = try await captureOnDemand(
                window: win,
                captureScale: base.backingScale,
                sequence: captureSequence,
                maxDimension: nil
            )
        }

        let cropRect = CGRect(
            x: (normX * Double(fullFrame.image.width)).rounded(.down),
            y: (normY * Double(fullFrame.image.height)).rounded(.down),
            width: max(16.0, (normW * Double(fullFrame.image.width)).rounded()),
            height: max(16.0, (normH * Double(fullFrame.image.height)).rounded())
        ).intersection(CGRect(x: 0, y: 0, width: fullFrame.image.width, height: fullFrame.image.height))
        guard !cropRect.isEmpty, let cropped = fullFrame.image.cropping(to: cropRect) else {
            throw VisionRefusal.invalidRequest
        }

        let cropDesktopBounds = WindowRect(
            x: base.windowBounds.x + (cropRect.origin.x / Double(fullFrame.image.width)) * base.windowBounds.width,
            y: base.windowBounds.y + (cropRect.origin.y / Double(fullFrame.image.height)) * base.windowBounds.height,
            width: (cropRect.width / Double(fullFrame.image.width)) * base.windowBounds.width,
            height: (cropRect.height / Double(fullFrame.image.height)) * base.windowBounds.height
        )

        overlay.flashInspectRegion(desktopRect: cropDesktopBounds)
        let id = UUID()
        let imageURL = scratchDir.appendingPathComponent("inspect_\(id.uuidString).\(imageFormat.fileExtension)")
        let encoded = try writeImage(cropped, to: imageURL, format: imageFormat, jpegQuality: jpegQuality)
        frameGeneration &+= 1
        physicalMonitor.arm()

        let record = VisionObservationRecord(
            id: id,
            frameGeneration: frameGeneration,
            scope: base.scope,
            displayID: base.displayID,
            mode: .onDemand,
            imageFormat: imageFormat,
            image: cropped,
            imageWidth: cropped.width,
            imageHeight: cropped.height,
            imageBytes: encoded.byteCount,
            windowBounds: cropDesktopBounds,
            fenceBounds: base.fenceBounds,
            isCropped: true,
            backingScale: base.backingScale,
            captureScale: base.backingScale,
            maxDimension: nil,
            observedAtNs: DispatchTime.now().uptimeNanoseconds,
            captureMs: fullFrame.captureDurationMs,
            encodeMs: encoded.encodeMs,
            imagePath: imageURL.path
        )
        activeObservation = record
        return record
    }

    /// Waits for a warm-stream repaint (for short <=400 ms settles) or sleeps the requested
    /// duration (for explicit >=500 ms waits on animated/loading UIs) while checking preemption.
    func waitForSettle(timeoutMs: Int) async throws -> (changed: Bool, elapsedMs: Double) {
        let clampedMs = min(max(timeoutMs, 50), 5_000)
        let started = DispatchTime.now().uptimeNanoseconds
        if physicalMonitor.isInterrupted {
            activeObservation = nil
            executor.releaseAll()
            throw VisionRefusal.userInterrupted
        }
        if clampedMs < 500, let stream = warmStream, let current = try? stream.latestFrame() {
            if (try? await stream.waitForFrame(afterSequence: current.sequence, timeoutMs: UInt64(clampedMs))) != nil {
                if physicalMonitor.isInterrupted {
                    activeObservation = nil
                    executor.releaseAll()
                    throw VisionRefusal.userInterrupted
                }
                let elapsed = Double(DispatchTime.now().uptimeNanoseconds - started) / 1_000_000.0
                return (true, elapsed)
            }
            let elapsed = Double(DispatchTime.now().uptimeNanoseconds - started) / 1_000_000.0
            return (false, elapsed)
        }
        let beforeSeq = (try? warmStream?.latestFrame())?.sequence
        let deadline = started + UInt64(clampedMs) * 1_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if physicalMonitor.isInterrupted {
                activeObservation = nil
                executor.releaseAll()
                throw VisionRefusal.userInterrupted
            }
            try await Task.sleep(nanoseconds: 40_000_000)
        }
        let afterSeq = (try? warmStream?.latestFrame())?.sequence
        let changed = beforeSeq != nil && afterSeq != nil && afterSeq != beforeSeq
        let elapsed = Double(DispatchTime.now().uptimeNanoseconds - started) / 1_000_000.0
        return (changed, elapsed)
    }

    /// Dispatches a semantic macOS navigation shortcut mapped locally to physical keys.
    func symbolicHotkey(observationID: UUID, name: String) async throws -> Double {
        let key = name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let combo: String
        switch key {
        case "spotlight": combo = "cmd+space"
        case "mission_control": combo = "ctrl+up"
        case "app_windows": combo = "ctrl+down"
        case "space_left": combo = "ctrl+left"
        case "space_right": combo = "ctrl+right"
        case "app_switcher": combo = "cmd+tab"
        default: throw VisionRefusal.invalidRequest
        }
        return try await hotkey(observationID: observationID, combo: combo)
    }

    func releaseInput() {
        executor.releaseAll()
        physicalMonitor.clearInterrupt()
    }
}

private func resolveApplicationURL(query: String) throws -> URL {
    if query.hasPrefix("/") {
        let direct = URL(fileURLWithPath: query)
        if FileManager.default.fileExists(atPath: direct.path) {
            return direct
        }
    }
    if let byBundle = NSWorkspace.shared.urlForApplication(withBundleIdentifier: query) {
        return byBundle
    }
    let cleanName = query.hasSuffix(".app") ? query : "\(query).app"
    let searchRoots = [
        "/System/Applications",
        "/Applications",
        "/System/Applications/Utilities",
        (NSHomeDirectory() as NSString).appendingPathComponent("Applications"),
        (NSHomeDirectory() as NSString).appendingPathComponent("Downloads"),
    ]
    for root in searchRoots {
        let candidate = URL(fileURLWithPath: root).appendingPathComponent(cleanName)
        if FileManager.default.fileExists(atPath: candidate.path) {
            return candidate
        }
    }
    // Case-insensitive exact match, then prefix/contains match (e.g. "Spotify" -> "Spotify (old).app").
    let lower = query.lowercased().replacingOccurrences(of: ".app", with: "")
    for root in searchRoots {
        if let entries = try? FileManager.default.contentsOfDirectory(atPath: root) {
            if let match = entries.first(where: {
                $0.hasSuffix(".app") && $0.dropLast(4).lowercased() == lower
            }) {
                return URL(fileURLWithPath: root).appendingPathComponent(match)
            }
        }
    }
    for root in searchRoots {
        if let entries = try? FileManager.default.contentsOfDirectory(atPath: root) {
            if let match = entries.first(where: {
                $0.hasSuffix(".app") && $0.dropLast(4).lowercased().hasPrefix(lower)
            }) {
                return URL(fileURLWithPath: root).appendingPathComponent(match)
            }
        }
    }
    throw VisionRefusal.invalidRequest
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
