import AppKit
import CoreGraphics
import Foundation

private struct PipeRequest: Decodable {
    let v: Int
    let op: String
    let mode: String?
    let imageFormat: String?
    let jpegQuality: Double?
    let captureScale: Double?
    let maxDimension: Int?
    let observation: String?
    let x: Double?
    let y: Double?
    let toX: Double?
    let toY: Double?
    let button: String?
    let deltaX: Int32?
    let deltaY: Int32?
    let text: String?
    let combo: String?
    let verifyVisualChange: Bool?
    let candidates: Int?
    let samples: Int?
    let mutation: String?
    let pid: Int32?
    let windowId: UInt32?
    let displayId: UInt32?
    let ownerContains: String?
    let width: Double?
    let height: Double?
    let app: String?
    let timeoutMs: Int?
    let name: String?
    let state: String?
    let caption: String?
    let micLevel: Double?
    let scope: String?
}

private struct PipeErrorReply: Encodable {
    let v = 1
    let error: String
}

private struct PipeStatusReply: Encodable {
    let v = 1
    let screenRecording: Bool
    let postEvent: Bool
    let accessibility: Bool
    let windowId: UInt32
    let backingScale: Double
    let canvasAxActionableCount: Int
}

private struct PipeObserveReply: Encodable {
    let v = 1
    let observation: String
    let frameGeneration: UInt64
    let mode: String
    let imageFormat: String
    let imagePath: String
    let imageWidth: Int
    let imageHeight: Int
    let imageBytes: Int
    let windowFrame: WindowRect
    let backingScale: Double
    let captureScale: Double
    let captureMs: Double
    let encodeMs: Double
}

private struct PipeClickReply: Encodable {
    let v = 1
    let verified: Bool
    let dispatchVerifyMs: Double
}

private struct PipeCounterReply: Encodable {
    let v = 1
    let state: CanvasFixtureState
    let canvasAxActionableCount: Int
}

private struct PipeBenchmarkReply: Encodable {
    let v = 1
    let benchmark: CaptureBenchmarkReport
}

private struct WindowLookupReply: Encodable {
    let v = 1
    let pid: Int32
    let windowId: UInt32
}

private struct WindowListReply: Encodable {
    let v = 1
    let windows: [WindowSummary]
}

private struct DisplayListReply: Encodable {
    let v = 1
    let displays: [DisplaySummary]
}

private struct PipeLaunchReply: Encodable {
    let v = 1
    let window: WindowSummary
}

private struct PipeWaitReply: Encodable {
    let v = 1
    let changed: Bool
    let elapsedMs: Double
}

private struct PipeTranscribeReply: Encodable {
    let v = 1
    let text: String
    let latencyMs: Double
}

@main
@MainActor
struct VisionPeer {
    private static let bundleIdentifier = "org.opengigantic.hachi.desktop-vision-fixture"

    static func main() async {
        let args = Array(CommandLine.arguments.dropFirst())
        if args.first == "--fixture" {
            guard let statePath = argValue("--state-file", in: args),
                  let sessionID = argValue("--session-id", in: args)
            else {
                FileHandle.standardError.write(Data("Missing --state-file or --session-id.\n".utf8))
                exit(EXIT_FAILURE)
            }
            let app = NSApplication.shared
            let delegate = VisionFixtureDelegate(
                stateURL: URL(fileURLWithPath: statePath),
                sessionID: sessionID
            )
            app.delegate = delegate
            withExtendedLifetime(delegate) { app.run() }
            return
        }

        let scratchPath = argValue("--scratch-dir", in: args) ?? NSTemporaryDirectory()
        let scratchDir = URL(fileURLWithPath: scratchPath, isDirectory: true)

        let targetPID = argValue("--target-pid", in: args).flatMap { pid_t($0) }
        let targetWindowID = argValue("--target-window-id", in: args).flatMap { UInt32($0) }
        let enableOverlay = args.contains("--overlay")
        let enableOrb = args.contains("--orb")
        let desktopMode = args.contains("--desktop")

        do {
            if args.contains("--pipe") {
                try await servePipe(
                    scratchDir: scratchDir,
                    targetPID: targetPID,
                    targetWindowID: targetWindowID,
                    enableOverlay: enableOverlay,
                    enableOrb: enableOrb,
                    desktopMode: desktopMode
                )
            } else if args.contains("--speech-pipe") {
                let wakeWord = argValue("--wake-word", in: args) ?? "hachi"
                let wakeEnabled = !args.contains("--no-wake")
                let steering = args.contains("--steering")
                let pushToCommand = args.contains("--push-to-command")
                let locale = argValue("--locale", in: args) ?? "en_US"
                try await serveSpeechPipe(
                    wakeWord: wakeWord,
                    wakeEnabled: wakeEnabled,
                    steering: steering,
                    pushToCommand: pushToCommand,
                    locale: locale,
                    enableOrb: enableOrb
                )
            } else if let filePath = argValue("--transcribe-file", in: args) {
                let locale = argValue("--locale", in: args) ?? "en_US"
                do {
                    let (text, latencyMs) = try await transcribeAudioFileOnDevice(
                        path: filePath,
                        localeIdentifier: locale
                    )
                    writeJSONLine(PipeTranscribeReply(text: text, latencyMs: latencyMs))
                } catch let err as SpeechPipeError {
                    writeJSONLine(PipeErrorReply(error: err.rawValue))
                }
            } else if args.contains("--list-windows") {
                let filter = argValue("--owner", in: args)
                writeJSONLine(WindowListReply(windows: listVisibleAppWindows(ownerContains: filter)))
            } else if args.contains("--native-checks") {
                try await runNativeContractChecks(scratchDir: scratchDir)
            } else if args.contains("--launch-app") {
                guard let appPath = argValue("--app-path", in: args) else {
                    throw VisionRefusal.invalidRequest
                }
                let filePath = argValue("--file", in: args)
                let found = try await launchExternalApp(appPath: appPath, filePath: filePath)
                writeJSONLine(found)
            } else if args.contains("--find-window") {
                let queryPID = argValue("--pid", in: args).flatMap { pid_t($0) }
                let queryBundle = argValue("--bundle-id", in: args)
                let found = try await waitForAppWindow(pid: queryPID, bundleID: queryBundle)
                writeJSONLine(found)
            } else if args.contains("--check-permission") {
                if !CGPreflightScreenCaptureAccess() {
                    writeJSONLine(PipeErrorReply(error: VisionRefusal.screenRecordingDenied.rawValue))
                    exit(0)
                }
                writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: 0))
            } else {
                FileHandle.standardError.write(
                    Data("Use --native-checks, --pipe --scratch-dir <dir>, or --check-permission.\n".utf8)
                )
                exit(2)
            }
        } catch {
            FileHandle.standardError.write(Data("Vision fixture failed: \(error)\n".utf8))
            exit(EXIT_FAILURE)
        }
    }

    private static func argValue(_ flag: String, in args: [String]) -> String? {
        guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
        return args[idx + 1]
    }

    private static func launchExternalApp(
        appPath: String,
        filePath: String?
    ) async throws -> WindowLookupReply {
        let appURL = URL(fileURLWithPath: appPath)
        let config = NSWorkspace.OpenConfiguration()
        config.createsNewApplicationInstance = true
        config.activates = true
        config.addsToRecentItems = false
        let running: NSRunningApplication
        if let filePath {
            let fileURL = URL(fileURLWithPath: filePath)
            running = try await NSWorkspace.shared.open(
                [fileURL],
                withApplicationAt: appURL,
                configuration: config
            )
        } else {
            running = try await NSWorkspace.shared.openApplication(
                at: appURL,
                configuration: config
            )
        }
        return try await waitForAppWindow(pid: running.processIdentifier, bundleID: nil)
    }

    private static func waitForAppWindow(
        pid: pid_t?,
        bundleID: String?
    ) async throws -> WindowLookupReply {
        let deadline = DispatchTime.now().uptimeNanoseconds + 6_000_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            let resolvedPID: pid_t?
            if let pid {
                resolvedPID = pid
            } else if let bundleID {
                resolvedPID = NSRunningApplication
                    .runningApplications(withBundleIdentifier: bundleID)
                    .last?.processIdentifier
            } else {
                resolvedPID = nil
            }
            if let targetPID = resolvedPID {
                if let app = NSRunningApplication(processIdentifier: targetPID) {
                    app.activate()
                }
                if let list = CGWindowListCopyWindowInfo(
                    [.optionOnScreenOnly, .excludeDesktopElements],
                    kCGNullWindowID
                ) as? [[String: Any]] {
                    for info in list {
                        guard let ownerPID = info[kCGWindowOwnerPID as String] as? Int32,
                              ownerPID == targetPID,
                              let layer = info[kCGWindowLayer as String] as? Int,
                              layer == 0,
                              let wid = info[kCGWindowNumber as String] as? UInt32,
                              let boundsDict = info[kCGWindowBounds as String] as? NSDictionary
                        else { continue }
                        var rect = CGRect.zero
                        if CGRectMakeWithDictionaryRepresentation(boundsDict, &rect),
                           rect.width >= 120, rect.height >= 120
                        {
                            return WindowLookupReply(pid: targetPID, windowId: wid)
                        }
                    }
                }
            }
            try await Task.sleep(nanoseconds: 40_000_000)
        }
        throw VisionRefusal.wrongWindow
    }

    private static func launchFixture(
        stateURL: URL,
        sessionID: String
    ) async throws -> (NSRunningApplication, CanvasFixtureState) {
        guard Bundle.main.bundleIdentifier == bundleIdentifier else {
            throw VisionRefusal.nativeError
        }
        let config = NSWorkspace.OpenConfiguration()
        config.arguments = ["--fixture", "--state-file", stateURL.path, "--session-id", sessionID]
        config.createsNewApplicationInstance = true
        config.activates = true
        config.addsToRecentItems = false
        let child = try await NSWorkspace.shared.openApplication(
            at: Bundle.main.bundleURL,
            configuration: config
        )
        let deadline = DispatchTime.now().uptimeNanoseconds + 5_000_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if let state = readState(from: stateURL),
               NSWorkspace.shared.frontmostApplication?.processIdentifier == child.processIdentifier,
               currentCGWindowBounds(windowID: CGWindowID(state.windowId)) != nil
            {
                return (child, state)
            }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        child.terminate()
        throw VisionRefusal.wrongWindow
    }

    private static func readState(from url: URL) -> CanvasFixtureState? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(CanvasFixtureState.self, from: data)
    }

    private static func sendMutation(
        _ command: FixtureControlCommand,
        sessionID: String,
        stateURL: URL,
        previousGeneration: Int
    ) async throws -> CanvasFixtureState {
        DistributedNotificationCenter.default().postNotificationName(
            Notification.Name(command.rawValue),
            object: sessionID,
            userInfo: nil,
            deliverImmediately: true
        )
        let deadline = DispatchTime.now().uptimeNanoseconds + 2_000_000_000
        while DispatchTime.now().uptimeNanoseconds < deadline {
            if let state = readState(from: stateURL), state.generation > previousGeneration {
                // Allow WindowServer one vsync to composite the updated canvas/occluder.
                try await Task.sleep(nanoseconds: 60_000_000)
                return state
            }
            try await Task.sleep(nanoseconds: 15_000_000)
        }
        throw VisionRefusal.nativeError
    }

    private static func runNativeContractChecks(scratchDir: URL) async throws {
        guard CGPreflightScreenCaptureAccess() else {
            throw VisionRefusal.screenRecordingDenied
        }
        guard CGPreflightPostEventAccess() else {
            throw VisionRefusal.postEventDenied
        }

        let sessionID = UUID().uuidString
        let stateURL = scratchDir.appendingPathComponent("fixture_state_\(sessionID).json")
        defer { try? FileManager.default.removeItem(at: stateURL) }

        let (child, initialState) = try await launchFixture(stateURL: stateURL, sessionID: sessionID)
        defer { child.terminate() }

        let pid = child.processIdentifier
        let windowID = CGWindowID(initialState.windowId)
        let session = VisionDesktopSession(pid: pid, windowID: windowID, scratchDir: scratchDir)
        defer { Task { await session.close() } }

        // 1. Verify canvas has zero actionable AX nodes.
        let axCount = countActionableCanvasAXNodes(pid: pid)
        try require(axCount == 0, "Expected 0 actionable AX nodes on canvas, got \(axCount).")

        // 2. Compare capture paths BEFORE enabling Quartz input.
        let bench = try await session.benchmarkCapturePaths(samples: 30, warmup: 5)
        print(
            String(
                format: "Capture benchmark (n=%d, %dx%d @ %.1fx): on_demand p50=%.2f ms p95=%.2f ms (png p50=%.2f ms) | warm_stream p50=%.2f ms p95=%.2f ms (png p50=%.2f ms)",
                bench.onDemand.samples,
                bench.imageWidth,
                bench.imageHeight,
                bench.captureScale,
                bench.onDemand.p50Ms,
                bench.onDemand.p95Ms,
                bench.onDemand.encodeP50Ms,
                bench.warmStream.p50Ms,
                bench.warmStream.p95Ms,
                bench.warmStream.encodeP50Ms
            )
        )

        // 3. Verify native backing-scale (2x Retina) click and independent counter == 1.
        let obsRetina = try await session.observe(mode: .warmStream)
        let armCenterRetina = armCenterInPicturePixels(state: initialState, obs: obsRetina)
        _ = try await session.click(
            observationID: obsRetina.id,
            pixelX: armCenterRetina.x,
            pixelY: armCenterRetina.y
        )
        try await Task.sleep(nanoseconds: 50_000_000)
        var state = try requireState(stateURL)
        try require(state.armPresses == 1 && state.decoyPresses == 0, "Retina click expected arm=1, got \(state.armPresses).")

        // 4. Verify stale/reused observation refusal.
        try await expectRefusal(.staleObservation) {
            _ = try await session.click(
                observationID: obsRetina.id,
                pixelX: armCenterRetina.x,
                pixelY: armCenterRetina.y
            )
        }
        state = try requireState(stateURL)
        try require(state.armPresses == 1, "Reused observation incremented counter.")

        // 5. Verify 1x display-scaling transform (picture pixels != 2x Retina backing pixels).
        let obs1x = try await session.observe(mode: .onDemand, captureScale: 1.0)
        let armCenter1x = armCenterInPicturePixels(state: state, obs: obs1x)
        _ = try await session.click(
            observationID: obs1x.id,
            pixelX: armCenter1x.x,
            pixelY: armCenter1x.y
        )
        try await Task.sleep(nanoseconds: 50_000_000)
        state = try requireState(stateURL)
        try require(state.armPresses == 2, "1x-scaled click expected arm=2, got \(state.armPresses).")

        // 6. Verify warm-stream reflects repaints (regression guard against frozen SCStream)
        // and ambiguous target refusal.
        let beforeAmbigWarm = try await session.observe(mode: .warmStream)
        state = try await sendMutation(.setAmbiguous, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        let obsAmbig = try await session.observe(mode: .warmStream)
        let dupCenterX = Int(((56.0 + 75.0) / obsAmbig.windowBounds.width) * Double(obsAmbig.imageWidth))
        let dupCenterY = Int(((state.contentOriginYFromTop + 186.0 + 30.0) / obsAmbig.windowBounds.height) * Double(obsAmbig.imageHeight))
        if let pBefore = extractPatch(from: beforeAmbigWarm.image, centerX: dupCenterX, centerY: dupCenterY, radius: 14),
           let pAfter = extractPatch(from: obsAmbig.image, centerX: dupCenterX, centerY: dupCenterY, radius: 14)
        {
            try require(
                normalizedMeanAbsDiff(pBefore, pAfter) > 0.15,
                "Warm SCStream did not reflect the repainted canvas."
            )
        }
        let centerAmbig = armCenterInPicturePixels(state: state, obs: obsAmbig)
        try await expectRefusal(.ambiguousTarget) {
            _ = try await session.click(
                observationID: obsAmbig.id,
                pixelX: centerAmbig.x,
                pixelY: centerAmbig.y,
                candidateCount: 2
            )
        }
        state = try requireState(stateURL)
        try require(state.armPresses == 2, "Ambiguous request incremented counter.")

        // 7. Reset and verify move-after-approval without focus change is refused (target_moved).
        state = try await sendMutation(.reset, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        let obsBeforeMove = try await session.observe(mode: .onDemand)
        let oldCenter = armCenterInPicturePixels(state: state, obs: obsBeforeMove)
        state = try await sendMutation(.moveTarget, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        try await expectRefusal(.targetMoved) {
            _ = try await session.click(
                observationID: obsBeforeMove.id,
                pixelX: oldCenter.x,
                pixelY: oldCenter.y
            )
        }
        state = try requireState(stateURL)
        try require(state.armPresses == 0, "Moved-target click incremented counter.")

        // 8. Verify occlusion refusal.
        state = try await sendMutation(.reset, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        let obsBeforeOcclude = try await session.observe(mode: .onDemand)
        let occludeCenter = armCenterInPicturePixels(state: state, obs: obsBeforeOcclude)
        state = try await sendMutation(.setOccluded, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        try await expectRefusal(.targetOccluded) {
            _ = try await session.click(
                observationID: obsBeforeOcclude.id,
                pixelX: occludeCenter.x,
                pixelY: occludeCenter.y
            )
        }
        state = try await sendMutation(.clearOccluded, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        try require(state.armPresses == 0, "Occluded click incremented counter.")

        // 9. Verify simulated Screen Recording denial, mid-session revocation, and PostEvent denial.
        var screenAllowed = false
        var postAllowed = true
        let gatedSession = VisionDesktopSession(
            pid: pid,
            windowID: windowID,
            scratchDir: scratchDir,
            screenRecordingAllowed: { screenAllowed },
            postEventAllowed: { postAllowed }
        )
        try await expectRefusal(.screenRecordingDenied) {
            _ = try await gatedSession.observe(mode: .onDemand)
        }
        screenAllowed = true
        let gatedObs = try await gatedSession.observe(mode: .onDemand)
        let gatedCenter = armCenterInPicturePixels(state: state, obs: gatedObs)
        screenAllowed = false
        try await expectRefusal(.screenRecordingDenied) {
            _ = try await gatedSession.click(observationID: gatedObs.id, pixelX: gatedCenter.x, pixelY: gatedCenter.y)
        }
        screenAllowed = true
        try await expectRefusal(.staleObservation) {
            _ = try await gatedSession.click(observationID: gatedObs.id, pixelX: gatedCenter.x, pixelY: gatedCenter.y)
        }
        let gatedObs2 = try await gatedSession.observe(mode: .onDemand)
        postAllowed = false
        try await expectRefusal(.postEventDenied) {
            _ = try await gatedSession.click(observationID: gatedObs2.id, pixelX: gatedCenter.x, pixelY: gatedCenter.y)
        }
        await gatedSession.close()
        state = try requireState(stateURL)
        try require(state.armPresses == 0, "Permission-denied check incremented counter.")

        // 10. Verify SecureInputFocus guard refuses keyboard injection.
        let secureOn = true
        let secureSession = VisionDesktopSession(
            pid: pid,
            windowID: windowID,
            scratchDir: scratchDir,
            secureInputActive: { secureOn }
        )
        let secObs1 = try await secureSession.observe(mode: .onDemand)
        try await expectRefusal(.secureInputActive) {
            _ = try await secureSession.typeText(observationID: secObs1.id, text: "secret")
        }
        let secObs2 = try await secureSession.observe(mode: .onDemand)
        try await expectRefusal(.secureInputActive) {
            _ = try await secureSession.hotkey(observationID: secObs2.id, combo: "cmd+s")
        }
        await secureSession.close()

        // 11. Verify physical-input preemption refuses queued action and releases held state.
        let preemptMonitor = PhysicalInputMonitor()
        let preemptSession = VisionDesktopSession(
            pid: pid,
            windowID: windowID,
            scratchDir: scratchDir,
            physicalMonitor: preemptMonitor
        )
        let preemptObs = try await preemptSession.observe(mode: .onDemand)
        let preemptCenter = armCenterInPicturePixels(state: state, obs: preemptObs)
        preemptMonitor.simulatePhysicalInput()
        try await expectRefusal(.userInterrupted) {
            _ = try await preemptSession.click(
                observationID: preemptObs.id,
                pixelX: preemptCenter.x,
                pixelY: preemptCenter.y
            )
        }
        try require(!preemptSession.executor.hasHeldInput, "Preempted session retained held input.")
        await preemptSession.close()
        state = try requireState(stateURL)
        try require(state.armPresses == 0, "Preempted click incremented counter.")

        // 12. Verify focus-safe click-through overlay does not steal focus or cause occlusion.
        session.enableOverlay()
        let overlayObs = try await session.observe(mode: .warmStream)
        let overlayCenter = armCenterInPicturePixels(state: state, obs: overlayObs)
        try require(
            NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
            "VisionOverlay stole focus from the target fixture window."
        )
        _ = try await session.click(
            observationID: overlayObs.id,
            pixelX: overlayCenter.x,
            pixelY: overlayCenter.y
        )
        try await Task.sleep(nanoseconds: 50_000_000)
        state = try requireState(stateURL)
        try require(state.armPresses == 1, "Overlay blocked click dispatch (arm=\(state.armPresses)).")

        // 13. Verify clipboard-preserving pasteText restores the user's NSPasteboard cleanly.
        let sentinel = "hachi-clipboard-sentinel-\(UUID().uuidString)"
        let pb = NSPasteboard.general
        pb.clearContents()
        _ = pb.setString(sentinel, forType: .string)
        let pasteObs = try await session.observe(mode: .onDemand)
        _ = try await session.pasteText(observationID: pasteObs.id, text: "Hachi paste test")
        let restored = pb.string(forType: .string)
        try require(restored == sentinel, "pasteText did not restore NSPasteboard (got \(restored ?? "nil")).")

        // 14. Verify full-display ScreenCaptureKit capture (excluding our own overlay PID).
        let displays = listActiveDisplays()
        try require(!displays.isEmpty, "Expected at least one active macOS display.")
        let dispObs = try await session.observeDisplay(
            mode: .warmStream,
            displayID: displays[0].displayId,
            captureScale: 1.0,
            imageFormat: .jpeg,
            maxDimension: 1280
        )
        try require(
            dispObs.imageWidth > 0 && dispObs.imageHeight > 0 && dispObs.imageBytes > 0,
            "Full-display observation produced an empty frame."
        )
        try? FileManager.default.removeItem(atPath: dispObs.imagePath)

        // 15. Verify high-res Retina inspectRegion crop + direct click inside crop coordinates.
        state = try await sendMutation(.reset, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        let lowResObs = try await session.observe(mode: .onDemand, captureScale: 1.0, imageFormat: .jpeg)
        let armLow = armCenterInPicturePixels(state: state, obs: lowResObs)
        let cropX = max(0.0, armLow.x - 90.0)
        let cropY = max(0.0, armLow.y - 45.0)
        let cropObs = try await session.inspectRegion(
            observationID: lowResObs.id,
            x: cropX,
            y: cropY,
            width: 180.0,
            height: 90.0,
            imageFormat: .jpeg
        )
        try require(
            cropObs.imageWidth > 180 && cropObs.imageHeight > 90,
            "inspectRegion expected Retina >1x crop dimensions, got \(cropObs.imageWidth)x\(cropObs.imageHeight)."
        )
        let armInCropX = ((armLow.x - cropX) / 180.0) * Double(cropObs.imageWidth)
        let armInCropY = ((armLow.y - cropY) / 90.0) * Double(cropObs.imageHeight)
        _ = try await session.click(
            observationID: cropObs.id,
            pixelX: armInCropX,
            pixelY: armInCropY,
            verifyVisualChange: false
        )
        try await Task.sleep(nanoseconds: 50_000_000)
        state = try requireState(stateURL)
        try require(state.armPresses == 1, "inspectRegion crop click expected arm=1, got \(state.armPresses).")
        try? FileManager.default.removeItem(atPath: lowResObs.imagePath)
        try? FileManager.default.removeItem(atPath: cropObs.imagePath)

        // 16. Verify waitForSettle returns cleanly either on live repaint or after timeout.
        let (waitChanged, waitMs) = try await session.waitForSettle(timeoutMs: 120)
        try require(
            waitMs >= 0.0 && waitMs < 1500.0 && (waitChanged || waitMs >= 40.0),
            "waitForSettle elapsed out of range: changed=\(waitChanged) ms=\(waitMs)."
        )

        // 17. Verify Swabble-style HachiUtteranceController wake-word latching, multi-chunk
        // accumulation, punctuation cleanup, validity filter, and echo gating.
        var capturedFinals: [String] = []
        var capturedStates: [HachiOrbState] = []
        let ctrl = HachiUtteranceController(
            config: SpeechWakeConfig(
                enabled: true,
                word: "hachi",
                aliases: ["hatchi"],
                silenceMsAfterSpeech: 5000,
                silenceMsAfterWakeOnly: 5000,
                echoTailSeconds: 0.9
            ),
            onWake: { _ in },
            onPartial: { _ in },
            onFinal: { text, _ in capturedFinals.append(text) },
            onStateChange: { st, _ in capturedStates.append(st) }
        )
        ctrl.handle(SpeechSegment(text: "random background speech", isFinal: true))
        try require(capturedFinals.isEmpty && ctrl.combinedText().isEmpty, "Wake gate accepted non-wake speech.")
        ctrl.handle(SpeechSegment(text: "Hachi, open Calculator", isFinal: true))
        ctrl.handle(SpeechSegment(text: "and compute 27 times 14.", isFinal: true))
        ctrl.flushNow()
        try require(
            capturedFinals == ["open Calculator and compute 27 times 14"],
            "Unexpected UtteranceController transcript: \(capturedFinals)."
        )
        // Echo gating while thinking must drop subsequent speech.
        ctrl.handle(SpeechSegment(text: "Hachi repeat echo", isFinal: true))
        ctrl.flushNow()
        try require(capturedFinals.count == 1, "Echo gate failed while in thinking state.")
        // Reject stray punctuation / 1-char fragments after wake word.
        ctrl.setExternalState(.idle)
        ctrl.handle(SpeechSegment(text: "Hachi ,", isFinal: true), now: Date().addingTimeInterval(2.0))
        ctrl.flushNow()
        try require(capturedFinals.count == 1, "Validity filter accepted punctuation-only prompt.")

        // 18. Verify Aurora Orb + NSStatusItem transitions cleanly without stealing focus.
        session.overlay.enableAuroraOrb(showStatusItem: true)
        session.overlay.setState(.heard, caption: "open Calculator", micLevel: 0.42)
        session.overlay.setState(.acting, caption: "clicking keypad")
        try await Task.sleep(nanoseconds: 50_000_000)
        try require(
            session.overlay.currentState == .acting,
            "Aurora orb failed to transition to acting state."
        )
        try require(
            NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
            "Aurora Orb + NSStatusItem stole focus from the target fixture window."
        )

        // 19. Verify zero-encode rearmObservation produces a fresh one-use token and dispatches clicks.
        state = try await sendMutation(.reset, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        let rearmed = try await session.rearmObservation(scope: .window)
        try require(
            rearmed.imageBytes == 0 && rearmed.encodeMs == 0.0 && rearmed.imagePath.isEmpty,
            "rearmObservation unexpectedly encoded an image (\(rearmed.imageBytes) bytes)."
        )
        let armRearmed = armCenterInPicturePixels(state: state, obs: rearmed)
        _ = try await session.click(
            observationID: rearmed.id,
            pixelX: armRearmed.x,
            pixelY: armRearmed.y,
            verifyVisualChange: false
        )
        try await Task.sleep(nanoseconds: 50_000_000)
        state = try requireState(stateURL)
        try require(state.armPresses == 1, "rearmObservation click expected arm=1, got \(state.armPresses).")

        // 20. Verify Liquid Glass full-screen perimeter, virtual Jarvis cursor, and user cursor preservation.
        state = try await sendMutation(.reset, sessionID: sessionID, stateURL: stateURL, previousGeneration: state.generation)
        session.enableOverlay()
        session.restoreUserCursor()
        let savedUserPos = CGPoint(x: 40.0, y: 40.0)
        CGWarpMouseCursorPosition(savedUserPos)
        try await Task.sleep(nanoseconds: 25_000_000)
        let glassObs = try await session.observe(mode: .warmStream)
        let armGlass = armCenterInPicturePixels(state: state, obs: glassObs)
        _ = try await session.click(
            observationID: glassObs.id,
            pixelX: armGlass.x,
            pixelY: armGlass.y,
            verifyVisualChange: false
        )
        try await Task.sleep(nanoseconds: 50_000_000)
        try require(
            session.overlay.isLiquidGlassActive && session.overlay.isVirtualCursorVisible,
            "Liquid Glass frame or Virtual Jarvis Cursor did not activate."
        )
        // Pointer stays on target mid-turn so hover menus & suboptions remain open,
        // then restores cleanly when the turn/session ends.
        session.restoreUserCursor()
        try await Task.sleep(nanoseconds: 25_000_000)
        let restoredCursor = CGEvent(source: nil)?.location ?? .zero
        try require(
            hypot(restoredCursor.x - savedUserPos.x, restoredCursor.y - savedUserPos.y) <= 8.0,
            "User physical cursor was not restored at turn end (expected near \(savedUserPos), got \(restoredCursor))."
        )
        state = try requireState(stateURL)
        try require(state.armPresses == 1, "Liquid Glass virtual-cursor click expected arm=1, got \(state.armPresses).")

        // 21. Verify mid-task Jarvis steering accepts wake-word speech while acting/thinking
        // while staying echo-gated during speaking.
        var steeredFinals: [String] = []
        let steerCtrl = HachiUtteranceController(
            config: SpeechWakeConfig(
                enabled: true,
                word: "jarvis",
                aliases: ["hey jarvis", "jarvus"],
                silenceMsAfterSpeech: 5000,
                silenceMsAfterWakeOnly: 5000,
                echoTailSeconds: 0.9,
                allowSteeringWhileBusy: true
            ),
            onWake: { _ in },
            onPartial: { _ in },
            onFinal: { text, _ in steeredFinals.append(text) },
            onStateChange: { _, _ in }
        )
        steerCtrl.setExternalState(.acting)
        steerCtrl.handle(SpeechSegment(text: "Jarvis, skip the ads and open paper two", isFinal: true))
        steerCtrl.flushNow()
        try require(
            steeredFinals == ["skip the ads and open paper two"],
            "Mid-task Jarvis steering failed during acting state: \(steeredFinals)."
        )
        steerCtrl.setExternalState(.speaking)
        steerCtrl.handle(SpeechSegment(text: "Jarvis echo while speaking", isFinal: true))
        steerCtrl.flushNow()
        try require(steeredFinals.count == 1, "Steering controller failed to echo-gate while speaking.")

        // 22. Verify Right-Option Push-to-Command standby -> orb show + dictation -> active turn
        // "Jarvis" wake-word steering -> speaking echo-gate -> return to standby.
        var pttFinals: [String] = []
        var pttOrbVisible = false
        let pttCtrl = HachiUtteranceController(
            config: SpeechWakeConfig(
                enabled: true,
                word: "jarvis",
                aliases: ["hey jarvis", "jarvus"],
                silenceMsAfterSpeech: 5000,
                silenceMsAfterWakeOnly: 5000,
                echoTailSeconds: 0.9,
                allowSteeringWhileBusy: true,
                pushToCommand: true
            ),
            onWake: { _ in },
            onPartial: { _ in },
            onFinal: { text, _ in pttFinals.append(text) },
            onStateChange: { st, _ in
                if st == .idle { pttOrbVisible = false }
            }
        )
        // Ambient speech in standby must be ignored until Right Option is pressed.
        pttCtrl.handle(SpeechSegment(text: "Jarvis open YouTube", isFinal: true))
        pttCtrl.flushNow()
        try require(pttFinals.isEmpty, "Push-to-Command standby should ignore ambient speech.")

        let hotkey = RightOptionHotkeyMonitor(
            onPress: {
                Task { @MainActor in
                    pttOrbVisible = true
                    pttCtrl.beginPushToCommand()
                }
            },
            onRelease: {
                Task { @MainActor in
                    pttCtrl.endPushToCommand(immediate: true)
                }
            }
        )
        hotkey.simulatePress()
        try await Task.sleep(nanoseconds: 30_000_000)
        try require(pttOrbVisible && pttCtrl.isPushToCommandActive, "Right Option press did not activate Jarvis orb.")
        pttCtrl.handle(SpeechSegment(text: "open YouTube and download Blender", isFinal: true))
        hotkey.simulateRelease()
        try await Task.sleep(nanoseconds: 30_000_000)
        try require(
            pttFinals == ["open YouTube and download Blender"],
            "Right Option release did not emit dictated goal: \(pttFinals)."
        )
        // During active turn (.acting), "Jarvis" wake word steers live without pressing Right Option.
        pttCtrl.setExternalState(.acting)
        pttCtrl.handle(SpeechSegment(text: "Jarvis, actually open ChatGPT first", isFinal: true))
        pttCtrl.flushNow()
        try require(
            pttFinals == ["open YouTube and download Blender", "actually open ChatGPT first"],
            "Mid-turn Jarvis wake steering after Right Option failed: \(pttFinals)."
        )
        pttCtrl.setExternalState(.idle)
        try require(!pttOrbVisible, "Returning to idle did not hide Push-to-Command orb.")

        await session.close()
        print("Twenty-two native vision checks passed: zero AX canvas nodes, on-demand vs warm-stream benchmark, Retina 2x & 1x scaling clicks, warm-stream repaint freshness, stale replay refusal, ambiguous refusal, moved-target refusal, occlusion refusal, Screen Recording / PostEvent denial & revocation, SecureInputFocus refusal, physical-input preemption, focus-safe overlay, clipboard-preserving pasteText, full-display capture, Retina inspectRegion crop click, waitForSettle, Swabble UtteranceController wake/echo gating, non-activating Aurora Orb + NSStatusItem, zero-encode rearmObservation, 120Hz GPU Liquid Glass + Virtual Jarvis Cursor + user cursor preservation, mid-task Jarvis steering, and Right-Option Push-to-Command lifecycle.")
    }

    private static func serveSpeechPipe(
        wakeWord: String,
        wakeEnabled: Bool,
        steering: Bool,
        pushToCommand: Bool,
        locale: String,
        enableOrb: Bool
    ) async throws {
        let overlay = VisionOverlayHUD()
        if enableOrb && !pushToCommand {
            overlay.enableAuroraOrb(showStatusItem: true)
        }
        let lowerWake = wakeWord.lowercased()
        let aliases: [String]
        if lowerWake == "jarvis" {
            aliases = ["hey jarvis", "jarvus", "hachi", "hey hachi"]
        } else if lowerWake == "hachi" {
            aliases = ["hatchi", "hachee", "hey hachi"]
        } else {
            aliases = []
        }
        let cfg = SpeechWakeConfig(
            enabled: wakeEnabled,
            word: wakeWord,
            aliases: aliases,
            allowSteeringWhileBusy: steering || pushToCommand,
            pushToCommand: pushToCommand
        )
        let controller = HachiUtteranceController(
            config: cfg,
            onWake: { live in
                writeJSONLine(SpeechPipeEvent(
                    event: "wake", text: live, state: "heard", micLevel: nil, latencyMs: nil, error: nil
                ))
            },
            onPartial: { live in
                writeJSONLine(SpeechPipeEvent(
                    event: "partial", text: live, state: "heard", micLevel: nil, latencyMs: nil, error: nil
                ))
            },
            onFinal: { prompt, ms in
                writeJSONLine(SpeechPipeEvent(
                    event: "final", text: prompt, state: "thinking", micLevel: nil, latencyMs: ms, error: nil
                ))
            },
            onStateChange: { st, cap in
                if enableOrb {
                    if pushToCommand {
                        if st == .idle {
                            overlay.hideAuroraOrb()
                        } else {
                            overlay.showAuroraOrb(centeredBottom: true, showStatusItem: true)
                        }
                    }
                    overlay.setState(st, caption: cap)
                }
                writeJSONLine(SpeechPipeEvent(
                    event: "state", text: cap.isEmpty ? nil : cap, state: st.rawValue,
                    micLevel: nil, latencyMs: nil, error: nil
                ))
            }
        )

        var hotkeyMonitor: RightOptionHotkeyMonitor?
        if pushToCommand {
            let monitor = RightOptionHotkeyMonitor(
                onPress: {
                    Task { @MainActor in
                        if enableOrb {
                            overlay.showAuroraOrb(centeredBottom: true, showStatusItem: true)
                        }
                        controller.beginPushToCommand()
                    }
                },
                onRelease: {
                    Task { @MainActor in
                        controller.endPushToCommand()
                    }
                }
            )
            _ = monitor.start()
            hotkeyMonitor = monitor
        }
        defer { hotkeyMonitor?.stop() }

        let pipeline = AppleSpeechPipeline()
        let stream: AsyncStream<SpeechSegment>
        do {
            stream = try await pipeline.start(localeIdentifier: locale) { level in
                if enableOrb {
                    Task { @MainActor in
                        overlay.updateMicLevel(level)
                    }
                }
            }
        } catch let err as SpeechPipeError {
            writeJSONLine(SpeechPipeEvent(
                event: "error", text: nil, state: "stopped", micLevel: nil, latencyMs: nil, error: err.rawValue
            ))
            overlay.disable()
            return
        }

        // Listen for stdin state/stop control messages in a detached reader thread.
        let stopFlag = Task.detached {
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            while let line = readLine(strippingNewline: true) {
                guard let data = line.data(using: .utf8),
                      let req = try? decoder.decode(PipeRequest.self, from: data),
                      req.v == 1
                else { continue }
                if req.op == "stop" {
                    await pipeline.stop()
                    return
                }
                if req.op == "set_state",
                   let rawState = req.state,
                   let parsed = HachiOrbState(rawValue: rawState.lowercased())
                {
                    let cap = req.caption ?? ""
                    await MainActor.run {
                        controller.setExternalState(parsed, caption: cap)
                    }
                } else if req.op == "flush" {
                    await MainActor.run {
                        controller.flushNow()
                    }
                }
            }
            await pipeline.stop()
        }

        writeJSONLine(SpeechPipeEvent(
            event: "ready", text: nil, state: "idle", micLevel: nil, latencyMs: nil, error: nil
        ))
        for await seg in stream {
            controller.handle(seg)
        }
        stopFlag.cancel()
        await pipeline.stop()
        overlay.disable()
    }

    private static func servePipe(
        scratchDir: URL,
        targetPID: pid_t? = nil,
        targetWindowID: UInt32? = nil,
        enableOverlay: Bool = false,
        enableOrb: Bool = false,
        desktopMode: Bool = false
    ) async throws {
        if !CGPreflightScreenCaptureAccess() {
            writeJSONLine(PipeErrorReply(error: VisionRefusal.screenRecordingDenied.rawValue))
            return
        }
        let sessionID = UUID().uuidString
        let stateURL = scratchDir.appendingPathComponent("pipe_state_\(sessionID).json")
        defer { try? FileManager.default.removeItem(at: stateURL) }

        var launchedChild: NSRunningApplication?
        let pid: pid_t
        let windowID: CGWindowID
        if let externalPID = targetPID, let externalWinID = targetWindowID {
            pid = externalPID
            windowID = CGWindowID(externalWinID)
        } else if desktopMode {
            pid = 0
            windowID = 0
        } else {
            let (child, initialState) = try await launchFixture(stateURL: stateURL, sessionID: sessionID)
            launchedChild = child
            pid = child.processIdentifier
            windowID = CGWindowID(initialState.windowId)
        }
        defer { launchedChild?.terminate() }

        let session = VisionDesktopSession(pid: pid, windowID: windowID, scratchDir: scratchDir)
        session.startPhysicalMonitor()
        if enableOverlay || enableOrb {
            session.overlay.enable(showAuroraOrb: enableOrb)
            session.overlay.onUserResumeRequested = {
                session.releaseInput()
            }
            session.overlay.onUserStopRequested = {
                session.releaseInput()
            }
        }

        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        while let line = readLine(strippingNewline: true) {
            guard !line.isEmpty else { continue }
            guard let data = line.data(using: .utf8),
                  let req = try? decoder.decode(PipeRequest.self, from: data),
                  req.v == 1
            else {
                writeJSONLine(PipeErrorReply(error: VisionRefusal.invalidRequest.rawValue))
                continue
            }

            do {
                switch req.op {
                case "status":
                    writeJSONLine(PipeStatusReply(
                        screenRecording: CGPreflightScreenCaptureAccess(),
                        postEvent: CGPreflightPostEventAccess(),
                        accessibility: AXIsProcessTrusted(),
                        windowId: UInt32(session.windowID),
                        backingScale: session.currentBackingScale(),
                        canvasAxActionableCount: countActionableCanvasAXNodes(pid: session.pid)
                    ))
                case "list_windows":
                    writeJSONLine(WindowListReply(
                        windows: listVisibleAppWindows(ownerContains: req.ownerContains)
                    ))
                case "list_displays":
                    writeJSONLine(DisplayListReply(displays: listActiveDisplays()))
                case "switch_window":
                    guard let newPID = req.pid, let newWID = req.windowId else {
                        throw VisionRefusal.invalidRequest
                    }
                    try await session.switchTarget(pid: newPID, windowID: CGWindowID(newWID))
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: 0))
                case "launch_app":
                    guard let appQuery = req.app, !appQuery.isEmpty else {
                        throw VisionRefusal.invalidRequest
                    }
                    let summary = try await session.launchApp(appNameOrBundleID: appQuery)
                    writeJSONLine(PipeLaunchReply(window: summary))
                case "inspect_region":
                    guard let x = req.x, let y = req.y, let width = req.width, let height = req.height else {
                        throw VisionRefusal.invalidRequest
                    }
                    let obsID = req.observation.flatMap { UUID(uuidString: $0) }
                    let fmt = ImageFormat(rawValue: req.imageFormat ?? "jpeg") ?? .jpeg
                    let obs = try await session.inspectRegion(
                        observationID: obsID,
                        x: x,
                        y: y,
                        width: width,
                        height: height,
                        imageFormat: fmt,
                        jpegQuality: req.jpegQuality ?? 0.85
                    )
                    writeJSONLine(PipeObserveReply(
                        observation: obs.id.uuidString.lowercased(),
                        frameGeneration: obs.frameGeneration,
                        mode: obs.mode.rawValue,
                        imageFormat: obs.imageFormat.rawValue,
                        imagePath: obs.imagePath,
                        imageWidth: obs.imageWidth,
                        imageHeight: obs.imageHeight,
                        imageBytes: obs.imageBytes,
                        windowFrame: obs.windowBounds,
                        backingScale: obs.backingScale,
                        captureScale: obs.captureScale,
                        captureMs: obs.captureMs,
                        encodeMs: obs.encodeMs
                    ))
                case "wait":
                    let (changed, elapsed) = try await session.waitForSettle(timeoutMs: req.timeoutMs ?? 500)
                    writeJSONLine(PipeWaitReply(changed: changed, elapsedMs: elapsed))
                case "symbolic_hotkey":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let symName = req.name
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let ms = try await session.symbolicHotkey(observationID: obsID, name: symName)
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "benchmark_capture":
                    let report = try await session.benchmarkCapturePaths(
                        samples: req.samples ?? 30,
                        warmup: 5,
                        captureScale: req.captureScale
                    )
                    writeJSONLine(PipeBenchmarkReply(benchmark: report))
                case "rearm":
                    let scope = CaptureScope(rawValue: req.scope ?? "window") ?? .window
                    let obs = try await session.rearmObservation(
                        scope: scope,
                        displayID: req.displayId,
                        captureScale: req.captureScale,
                        maxDimension: req.maxDimension
                    )
                    writeJSONLine(PipeObserveReply(
                        observation: obs.id.uuidString.lowercased(),
                        frameGeneration: obs.frameGeneration,
                        mode: obs.mode.rawValue,
                        imageFormat: obs.imageFormat.rawValue,
                        imagePath: obs.imagePath,
                        imageWidth: obs.imageWidth,
                        imageHeight: obs.imageHeight,
                        imageBytes: obs.imageBytes,
                        windowFrame: obs.windowBounds,
                        backingScale: obs.backingScale,
                        captureScale: obs.captureScale,
                        captureMs: obs.captureMs,
                        encodeMs: obs.encodeMs
                    ))
                case "observe":
                    let mode = CaptureMode(rawValue: req.mode ?? "on_demand") ?? .onDemand
                    let fmt = ImageFormat(rawValue: req.imageFormat ?? "png") ?? .png
                    let obs = try await session.observe(
                        mode: mode,
                        captureScale: req.captureScale,
                        imageFormat: fmt,
                        jpegQuality: req.jpegQuality ?? 0.80,
                        maxDimension: req.maxDimension
                    )
                    writeJSONLine(PipeObserveReply(
                        observation: obs.id.uuidString.lowercased(),
                        frameGeneration: obs.frameGeneration,
                        mode: obs.mode.rawValue,
                        imageFormat: obs.imageFormat.rawValue,
                        imagePath: obs.imagePath,
                        imageWidth: obs.imageWidth,
                        imageHeight: obs.imageHeight,
                        imageBytes: obs.imageBytes,
                        windowFrame: obs.windowBounds,
                        backingScale: obs.backingScale,
                        captureScale: obs.captureScale,
                        captureMs: obs.captureMs,
                        encodeMs: obs.encodeMs
                    ))
                case "observe_display":
                    let mode = CaptureMode(rawValue: req.mode ?? "warm_stream") ?? .warmStream
                    let fmt = ImageFormat(rawValue: req.imageFormat ?? "jpeg") ?? .jpeg
                    let obs = try await session.observeDisplay(
                        mode: mode,
                        displayID: req.displayId,
                        captureScale: req.captureScale,
                        imageFormat: fmt,
                        jpegQuality: req.jpegQuality ?? 0.80,
                        maxDimension: req.maxDimension ?? 1440
                    )
                    writeJSONLine(PipeObserveReply(
                        observation: obs.id.uuidString.lowercased(),
                        frameGeneration: obs.frameGeneration,
                        mode: obs.mode.rawValue,
                        imageFormat: obs.imageFormat.rawValue,
                        imagePath: obs.imagePath,
                        imageWidth: obs.imageWidth,
                        imageHeight: obs.imageHeight,
                        imageBytes: obs.imageBytes,
                        windowFrame: obs.windowBounds,
                        backingScale: obs.backingScale,
                        captureScale: obs.captureScale,
                        captureMs: obs.captureMs,
                        encodeMs: obs.encodeMs
                    ))
                case "click":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let x = req.x,
                          let y = req.y
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let btn = MouseButtonKind(rawValue: req.button ?? "left") ?? .left
                    let ms = try await session.click(
                        observationID: obsID,
                        pixelX: x,
                        pixelY: y,
                        button: btn,
                        candidateCount: req.candidates ?? 1,
                        verifyVisualChange: req.verifyVisualChange ?? true
                    )
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "drag":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let x = req.x, let y = req.y,
                          let toX = req.toX, let toY = req.toY
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let ms = try await session.drag(
                        observationID: obsID,
                        fromX: x, fromY: y,
                        toX: toX, toY: toY
                    )
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "scroll":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let x = req.x, let y = req.y
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let ms = try await session.scroll(
                        observationID: obsID,
                        pixelX: x, pixelY: y,
                        deltaX: req.deltaX ?? 0,
                        deltaY: req.deltaY ?? 0
                    )
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "type_text":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let text = req.text
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let ms = try await session.typeText(observationID: obsID, text: text)
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "paste_text":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let text = req.text
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let ms = try await session.pasteText(observationID: obsID, text: text)
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "hotkey":
                    guard let obsStr = req.observation,
                          let obsID = UUID(uuidString: obsStr),
                          let combo = req.combo
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    let ms = try await session.hotkey(observationID: obsID, combo: combo)
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
                case "set_overlay_state":
                    guard let rawState = req.state,
                          let parsed = HachiOrbState(rawValue: rawState.lowercased())
                    else {
                        throw VisionRefusal.invalidRequest
                    }
                    session.overlay.setState(parsed, caption: req.caption, micLevel: req.micLevel)
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: 0))
                case "release":
                    session.releaseInput()
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: 0))
                case "read_counter":
                    let state = try requireState(stateURL)
                    writeJSONLine(PipeCounterReply(
                        state: state,
                        canvasAxActionableCount: countActionableCanvasAXNodes(pid: pid)
                    ))
                case "mutate_fixture":
                    let current = try requireState(stateURL)
                    let cmd: FixtureControlCommand
                    switch req.mutation {
                    case "reset": cmd = .reset
                    case "move_target": cmd = .moveTarget
                    case "set_ambiguous": cmd = .setAmbiguous
                    case "set_occluded": cmd = .setOccluded
                    case "clear_occluded": cmd = .clearOccluded
                    default: throw VisionRefusal.invalidRequest
                    }
                    let updated = try await sendMutation(
                        cmd,
                        sessionID: sessionID,
                        stateURL: stateURL,
                        previousGeneration: current.generation
                    )
                    writeJSONLine(PipeCounterReply(
                        state: updated,
                        canvasAxActionableCount: countActionableCanvasAXNodes(pid: pid)
                    ))
                default:
                    throw VisionRefusal.invalidRequest
                }
            } catch let refusal as VisionRefusal {
                writeJSONLine(PipeErrorReply(error: refusal.rawValue))
            } catch {
                writeJSONLine(PipeErrorReply(error: VisionRefusal.nativeError.rawValue))
            }
        }
        await session.close()
    }

    private static func armCenterInPicturePixels(
        state: CanvasFixtureState,
        obs: VisionObservationRecord
    ) -> CGPoint {
        let localX = state.armRect.x + state.armRect.width / 2.0
        let localY = state.contentOriginYFromTop + state.armRect.y + state.armRect.height / 2.0
        let px = (localX / obs.windowBounds.width) * Double(obs.imageWidth)
        let py = (localY / obs.windowBounds.height) * Double(obs.imageHeight)
        return CGPoint(x: px, y: py)
    }

    private static func requireState(_ url: URL) throws -> CanvasFixtureState {
        guard let state = readState(from: url) else {
            throw VisionRefusal.nativeError
        }
        return state
    }

    private static func expectRefusal(
        _ expected: VisionRefusal,
        _ action: () async throws -> Void
    ) async throws {
        do {
            try await action()
        } catch let actual as VisionRefusal where actual == expected {
            return
        }
        throw VisionRefusal.nativeError
    }

    private static func require(_ condition: Bool, _ message: String) throws {
        if !condition {
            FileHandle.standardError.write(Data("Assertion failed: \(message)\n".utf8))
            throw VisionRefusal.nativeError
        }
    }

    private static func writeJSONLine<T: Encodable>(_ value: T) {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        guard let data = try? encoder.encode(value) else { return }
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
    }
}
