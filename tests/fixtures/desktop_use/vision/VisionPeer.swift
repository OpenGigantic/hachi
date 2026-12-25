import AppKit
import CoreGraphics
import Foundation

private struct PipeRequest: Decodable {
    let v: Int
    let op: String
    let mode: String?
    let captureScale: Double?
    let observation: String?
    let x: Double?
    let y: Double?
    let candidates: Int?
    let samples: Int?
    let mutation: String?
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
    let imagePath: String
    let imageWidth: Int
    let imageHeight: Int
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

        do {
            if args.contains("--pipe") {
                try await servePipe(scratchDir: scratchDir)
            } else if args.contains("--native-checks") {
                try await runNativeContractChecks(scratchDir: scratchDir)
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

        await session.close()
        print("Nine native vision checks passed: zero AX canvas nodes, on-demand vs warm-stream benchmark, Retina 2x & 1x scaling clicks, stale replay refusal, ambiguous refusal, moved-target refusal, occlusion refusal, and Screen Recording / PostEvent denial & revocation.")
    }

    private static func servePipe(scratchDir: URL) async throws {
        if !CGPreflightScreenCaptureAccess() {
            writeJSONLine(PipeErrorReply(error: VisionRefusal.screenRecordingDenied.rawValue))
            return
        }
        let sessionID = UUID().uuidString
        let stateURL = scratchDir.appendingPathComponent("pipe_state_\(sessionID).json")
        defer { try? FileManager.default.removeItem(at: stateURL) }

        let (child, initialState) = try await launchFixture(stateURL: stateURL, sessionID: sessionID)
        defer { child.terminate() }

        let pid = child.processIdentifier
        let windowID = CGWindowID(initialState.windowId)
        let session = VisionDesktopSession(pid: pid, windowID: windowID, scratchDir: scratchDir)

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
                        windowId: initialState.windowId,
                        backingScale: session.currentBackingScale(),
                        canvasAxActionableCount: countActionableCanvasAXNodes(pid: pid)
                    ))
                case "benchmark_capture":
                    let report = try await session.benchmarkCapturePaths(
                        samples: req.samples ?? 30,
                        warmup: 5,
                        captureScale: req.captureScale
                    )
                    writeJSONLine(PipeBenchmarkReply(benchmark: report))
                case "observe":
                    let mode = CaptureMode(rawValue: req.mode ?? "on_demand") ?? .onDemand
                    let obs = try await session.observe(mode: mode, captureScale: req.captureScale)
                    writeJSONLine(PipeObserveReply(
                        observation: obs.id.uuidString.lowercased(),
                        frameGeneration: obs.frameGeneration,
                        mode: obs.mode.rawValue,
                        imagePath: obs.imagePath,
                        imageWidth: obs.imageWidth,
                        imageHeight: obs.imageHeight,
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
                    let ms = try await session.click(
                        observationID: obsID,
                        pixelX: x,
                        pixelY: y,
                        candidateCount: req.candidates ?? 1
                    )
                    writeJSONLine(PipeClickReply(verified: true, dispatchVerifyMs: ms))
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
