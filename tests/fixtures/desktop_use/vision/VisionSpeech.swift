import AVFoundation
import Carbon
import CoreGraphics
import Foundation
import os
import Speech

/// On-device macOS 26 Speech.framework pipeline + Swabble-style UtteranceController.
/// Ported from JARVIS's swabble-jarvis.patch with in-memory echo gating over NDJSON pipes
/// (eliminating stale file polling) and a shared AVAudioEngine RMS tap for the Aurora orb.

struct SpeechSegment: Sendable {
    let text: String
    let isFinal: Bool
}

enum SpeechPipeError: String, Error {
    case authorizationDenied = "speech_authorization_denied"
    case micDenied = "microphone_denied"
    case formatUnavailable = "speech_format_unavailable"
    case invalidFile = "invalid_audio_file"
    case transcriptionFailed = "speech_transcription_failed"
}

struct SpeechPipeEvent: Encodable {
    let v = 1
    let event: String
    let text: String?
    let state: String?
    let micLevel: Double?
    let latencyMs: Double?
    let error: String?
}

struct SpeechWakeConfig: Sendable {
    let enabled: Bool
    let word: String
    let aliases: [String]
    let silenceMsAfterSpeech: UInt64
    let silenceMsAfterWakeOnly: UInt64
    let echoTailSeconds: TimeInterval
    let allowSteeringWhileBusy: Bool
    let pushToCommand: Bool

    init(
        enabled: Bool = true,
        word: String = "hachi",
        aliases: [String] = ["hatchi", "hachee", "hey hachi"],
        silenceMsAfterSpeech: UInt64 = 1400,
        silenceMsAfterWakeOnly: UInt64 = 3500,
        echoTailSeconds: TimeInterval = 0.9,
        allowSteeringWhileBusy: Bool = false,
        pushToCommand: Bool = false
    ) {
        self.enabled = enabled
        self.word = word
        self.aliases = aliases
        self.silenceMsAfterSpeech = silenceMsAfterSpeech
        self.silenceMsAfterWakeOnly = silenceMsAfterWakeOnly
        self.echoTailSeconds = echoTailSeconds
        self.allowSteeringWhileBusy = allowSteeringWhileBusy
        self.pushToCommand = pushToCommand
    }
}

/// Global listen-only CGEvent tap monitoring strictly the Right Option key (kVK_RightOption = 61)
/// for Push-to-Command Jarvis activation without interfering with Left Option typing.
final class RightOptionHotkeyMonitor: @unchecked Sendable {
    private struct State {
        var pressed = false
    }

    private let state = OSAllocatedUnfairLock(initialState: State())
    private var tapThread: Thread?
    private var runLoop: CFRunLoop?
    private var eventTap: CFMachPort?
    private let onPress: @Sendable () -> Void
    private let onRelease: @Sendable () -> Void

    init(
        onPress: @escaping @Sendable () -> Void,
        onRelease: @escaping @Sendable () -> Void
    ) {
        self.onPress = onPress
        self.onRelease = onRelease
    }

    func start() -> Bool {
        guard tapThread == nil else { return true }
        let mask: CGEventMask = (1 << CGEventType.flagsChanged.rawValue)
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .listenOnly,
            eventsOfInterest: mask,
            callback: { _, type, event, refcon in
                if let refcon, type == .flagsChanged {
                    let monitor = Unmanaged<RightOptionHotkeyMonitor>.fromOpaque(refcon).takeUnretainedValue()
                    let keyCode = event.getIntegerValueField(.keyboardEventKeycode)
                    if keyCode == Int64(kVK_RightOption) {
                        monitor.handleFlagChange(optionDown: event.flags.contains(.maskAlternate))
                    }
                }
                return Unmanaged.passUnretained(event)
            },
            userInfo: selfPtr
        ) else {
            return false
        }

        eventTap = tap
        let ready = DispatchSemaphore(value: 0)
        let thread = Thread { [weak self] in
            guard let self, let tap = self.eventTap else {
                ready.signal()
                return
            }
            let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
            let rl = CFRunLoopGetCurrent()
            self.runLoop = rl
            CFRunLoopAddSource(rl, source, .commonModes)
            CGEvent.tapEnable(tap: tap, enable: true)
            ready.signal()
            CFRunLoopRun()
        }
        thread.name = "org.opengigantic.hachi.speech.right-option-ptt"
        tapThread = thread
        thread.start()
        _ = ready.wait(timeout: .now() + 0.5)
        return true
    }

    func stop() {
        if let tap = eventTap {
            CGEvent.tapEnable(tap: tap, enable: false)
        }
        if let rl = runLoop {
            CFRunLoopStop(rl)
            runLoop = nil
        }
        eventTap = nil
        tapThread = nil
    }

    func simulatePress() {
        handleFlagChange(optionDown: true)
    }

    func simulateRelease() {
        handleFlagChange(optionDown: false)
    }

    private func handleFlagChange(optionDown: Bool) {
        let transition: Bool? = state.withLock { s in
            if optionDown && !s.pressed {
                s.pressed = true
                return true
            }
            if !optionDown && s.pressed {
                s.pressed = false
                return false
            }
            return nil
        }
        if transition == true {
            onPress()
        } else if transition == false {
            onRelease()
        }
    }
}

/// Manages wake-word latching, multi-chunk utterance accumulation, silence endpointing,
/// and echo gating without polling external files.
@MainActor
final class HachiUtteranceController {
    private let config: SpeechWakeConfig
    private let onWake: (String) -> Void
    private let onPartial: (String) -> Void
    private let onFinal: (String, Double) -> Void
    private let onStateChange: (HachiOrbState, String) -> Void

    private var armed = false
    private var armedAtNs: UInt64 = 0
    private var pttActive = false
    private var committedChunks: [String] = []
    private var currentVolatile = ""
    private var silenceTask: Task<Void, Never>?
    private var pttReleaseTask: Task<Void, Never>?
    private var externalState: HachiOrbState = .idle
    private var ignoreUntil = Date.distantPast

    var isPushToCommandActive: Bool { pttActive }

    init(
        config: SpeechWakeConfig,
        onWake: @escaping (String) -> Void,
        onPartial: @escaping (String) -> Void,
        onFinal: @escaping (String, Double) -> Void,
        onStateChange: @escaping (HachiOrbState, String) -> Void
    ) {
        self.config = config
        self.onWake = onWake
        self.onPartial = onPartial
        self.onFinal = onFinal
        self.onStateChange = onStateChange
    }

    func setExternalState(_ newState: HachiOrbState, caption: String = "") {
        let wasGated = isGatedState(externalState)
        externalState = newState
        if isGatedState(newState) && !pttActive {
            resetAccumulator(notifyIdle: false)
        } else if wasGated && !isGatedState(newState) {
            ignoreUntil = Date().addingTimeInterval(config.echoTailSeconds)
        }
        onStateChange(newState, caption)
    }

    /// Activates Push-to-Command dictation when the user presses Right Option.
    func beginPushToCommand() {
        pttReleaseTask?.cancel()
        pttReleaseTask = nil
        silenceTask?.cancel()
        silenceTask = nil
        pttActive = true
        armed = true
        armedAtNs = DispatchTime.now().uptimeNanoseconds
        committedChunks.removeAll()
        currentVolatile = ""
        ignoreUntil = Date.distantPast
        onStateChange(.heard, "Listening...")
        onWake("")
    }

    /// Ends Push-to-Command dictation when the user releases Right Option.
    func endPushToCommand(immediate: Bool = false) {
        guard pttActive else { return }
        pttActive = false
        pttReleaseTask?.cancel()
        if immediate {
            flushUtterance()
            return
        }
        // Tail grace lets Apple SpeechAnalyzer flush the final spoken words after key release.
        pttReleaseTask = Task { @MainActor [weak self] in
            do {
                try await Task.sleep(for: .milliseconds(700))
            } catch {
                return
            }
            self?.flushUtterance()
        }
    }

    func handle(_ seg: SpeechSegment, now: Date = Date()) {
        if !pttActive && shouldIgnoreAudio(now: now) {
            if armed {
                resetAccumulator(notifyIdle: false)
            }
            return
        }
        let raw = seg.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return }

        // In Push-to-Command mode while idle (standby), ignore ambient speech unless Right Option is held.
        if config.pushToCommand && externalState == .idle && !pttActive && !armed {
            return
        }

        if !armed {
            if config.enabled {
                guard Self.matchesWake(text: raw, config: config) else { return }
            }
            armed = true
            armedAtNs = DispatchTime.now().uptimeNanoseconds
            let afterWake = config.enabled ? Self.extractAfterWake(text: raw, config: config) : raw
            if seg.isFinal {
                appendCommitted(afterWake)
                currentVolatile = ""
            } else {
                currentVolatile = afterWake
            }
            let live = combinedText()
            onStateChange(.heard, live.isEmpty ? "Listening..." : live)
            onWake(live)
            scheduleFlush()
            return
        }

        let stripWake = !pttActive && config.enabled && Self.matchesWake(text: raw, config: config)
        let piece = stripWake ? Self.extractAfterWake(text: raw, config: config) : raw
        if seg.isFinal {
            appendCommitted(piece)
            currentVolatile = ""
        } else {
            currentVolatile = piece
        }
        let live = combinedText()
        if !live.isEmpty {
            onStateChange(.heard, live)
            onPartial(live)
        }
        if !pttActive {
            scheduleFlush()
        }
    }

    /// Forces immediate endpointing (used for push-to-talk release and deterministic checks).
    func flushNow() {
        flushUtterance()
    }

    private func isGatedState(_ s: HachiOrbState) -> Bool {
        if config.allowSteeringWhileBusy {
            return s == .speaking
        }
        return s == .thinking || s == .acting || s == .speaking
    }

    private func shouldIgnoreAudio(now: Date) -> Bool {
        if isGatedState(externalState) { return true }
        return now < ignoreUntil
    }

    private func appendCommitted(_ text: String) {
        let cleaned = Self.clean(text)
        guard !cleaned.isEmpty else { return }
        if let last = committedChunks.last, last.caseInsensitiveCompare(cleaned) == .orderedSame {
            return
        }
        committedChunks.append(cleaned)
    }

    func combinedText() -> String {
        var parts = committedChunks
        let vol = Self.clean(currentVolatile)
        if !vol.isEmpty {
            if let last = parts.last, last.caseInsensitiveCompare(vol) == .orderedSame {
                // Avoid duplicating an identical final + volatile segment.
            } else {
                parts.append(vol)
            }
        }
        return Self.clean(parts.joined(separator: " "))
    }

    private func scheduleFlush() {
        silenceTask?.cancel()
        let hasText = !combinedText().isEmpty
        let delayMs = hasText ? config.silenceMsAfterSpeech : config.silenceMsAfterWakeOnly
        silenceTask = Task { @MainActor [weak self] in
            do {
                try await Task.sleep(for: .milliseconds(delayMs))
            } catch {
                return
            }
            self?.flushUtterance()
        }
    }

    private func flushUtterance() {
        let prompt = combinedText()
        let elapsedMs = armedAtNs > 0
            ? Double(DispatchTime.now().uptimeNanoseconds - armedAtNs) / 1_000_000.0
            : 0.0
        resetAccumulator(notifyIdle: false)

        guard Self.isValidPrompt(prompt) else {
            onStateChange(.idle, "")
            return
        }
        externalState = .thinking
        onStateChange(.thinking, prompt)
        onFinal(prompt, elapsedMs)
    }

    private func resetAccumulator(notifyIdle: Bool) {
        silenceTask?.cancel()
        silenceTask = nil
        pttReleaseTask?.cancel()
        pttReleaseTask = nil
        pttActive = false
        armed = false
        armedAtNs = 0
        committedChunks.removeAll()
        currentVolatile = ""
        if notifyIdle {
            onStateChange(.idle, "")
        }
    }

    static func matchesWake(text: String, config: SpeechWakeConfig) -> Bool {
        let lowered = text.lowercased()
        if !config.word.isEmpty, lowered.contains(config.word.lowercased()) {
            return true
        }
        return config.aliases.contains(where: { !$0.isEmpty && lowered.contains($0.lowercased()) })
    }

    static func extractAfterWake(text: String, config: SpeechWakeConfig) -> String {
        let triggers = [config.word] + config.aliases
        var earliestEnd: String.Index?
        for trigger in triggers where !trigger.isEmpty {
            if let range = text.range(of: trigger, options: [.caseInsensitive]) {
                if earliestEnd == nil || range.upperBound < earliestEnd! {
                    earliestEnd = range.upperBound
                }
            }
        }
        guard let end = earliestEnd else {
            return text.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return String(text[end...]).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func clean(_ text: String) -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let chars = Array(trimmed)
        let junk: Set<Character> = [",", ".", ";", ":", "!", "?", "\u{2013}", "\u{2014}", "-"]
        let useful = chars.indices.filter { !junk.contains(chars[$0]) }
        guard let first = useful.first, let last = useful.last else { return "" }
        return String(chars[first...last]).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func isValidPrompt(_ text: String) -> Bool {
        let words = text.split(whereSeparator: { $0.isWhitespace })
        if words.count >= 2 { return true }
        if let only = words.first {
            return only.filter { $0.isLetter }.count >= 4
        }
        return false
    }
}

/// Converts AVAudioPCMBuffer to the format expected by macOS 26 SpeechAnalyzer.
private final class SpeechBufferConverter {
    private var converter: AVAudioConverter?

    func convert(_ buffer: AVAudioPCMBuffer, to targetFormat: AVAudioFormat) throws -> AVAudioPCMBuffer {
        if buffer.format == targetFormat {
            return buffer
        }
        if converter == nil || converter?.inputFormat != buffer.format || converter?.outputFormat != targetFormat {
            converter = AVAudioConverter(from: buffer.format, to: targetFormat)
        }
        guard let active = converter else {
            throw SpeechPipeError.formatUnavailable
        }
        let ratio = targetFormat.sampleRate / max(1.0, buffer.format.sampleRate)
        let frameCap = AVAudioFrameCount((Double(buffer.frameLength) * ratio).rounded(.up)) + 32
        guard let out = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: frameCap) else {
            throw SpeechPipeError.formatUnavailable
        }
        var consumed = false
        var err: NSError?
        active.convert(to: out, error: &err) { _, outStatus in
            if consumed {
                outStatus.pointee = .noDataNow
                return nil
            }
            consumed = true
            outStatus.pointee = .haveData
            return buffer
        }
        if err != nil {
            throw SpeechPipeError.formatUnavailable
        }
        return out
    }
}

/// Single shared AVAudioEngine tap feeding SpeechAnalyzer + live RMS mic level.
@available(macOS 26.0, *)
actor AppleSpeechPipeline {
    private struct BoxedBuffer: @unchecked Sendable {
        let buffer: AVAudioPCMBuffer
    }

    private var engine = AVAudioEngine()
    private var transcriber: SpeechTranscriber?
    private var analyzer: SpeechAnalyzer?
    private var inputContinuation: AsyncStream<AnalyzerInput>.Continuation?
    private var resultTask: Task<Void, Never>?
    private let converter = SpeechBufferConverter()

    func start(
        localeIdentifier: String = "en_US",
        onMicLevel: (@Sendable (Double) -> Void)? = nil
    ) async throws -> AsyncStream<SpeechSegment> {
        let speechAuth = await requestSpeechAuthorization()
        guard speechAuth == .authorized else {
            throw SpeechPipeError.authorizationDenied
        }
        let micGranted = await requestMicAuthorization()
        guard micGranted else {
            throw SpeechPipeError.micDenied
        }

        let module = SpeechTranscriber(
            locale: Locale(identifier: localeIdentifier),
            transcriptionOptions: [],
            reportingOptions: [.volatileResults],
            attributeOptions: []
        )
        transcriber = module
        guard let analyzerFormat = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [module]) else {
            throw SpeechPipeError.formatUnavailable
        }
        let activeAnalyzer = SpeechAnalyzer(modules: [module])
        analyzer = activeAnalyzer

        let (inputStream, continuation) = AsyncStream<AnalyzerInput>.makeStream()
        inputContinuation = continuation

        let inputNode = engine.inputNode
        let inputFormat = inputNode.outputFormat(forBus: 0)
        inputNode.removeTap(onBus: 0)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: inputFormat) { [weak self] buffer, _ in
            if let onMicLevel, let samples = buffer.floatChannelData?[0] {
                let n = Int(buffer.frameLength)
                if n > 0 {
                    var sum: Float = 0
                    for i in 0..<n { sum += samples[i] * samples[i] }
                    let rms = sqrt(sum / Float(n))
                    let level = min(1.0, max(0.0, Double(rms * 11.0)))
                    onMicLevel(level)
                }
            }
            guard let self else { return }
            let boxed = BoxedBuffer(buffer: buffer)
            Task { await self.handleBuffer(boxed.buffer, targetFormat: analyzerFormat) }
        }

        engine.prepare()
        try engine.start()
        try await activeAnalyzer.start(inputSequence: inputStream)

        return AsyncStream { outCont in
            self.resultTask = Task {
                do {
                    for try await result in module.results {
                        let text = String(result.text.characters)
                        outCont.yield(SpeechSegment(text: text, isFinal: result.isFinal))
                    }
                } catch {
                    // Stream terminated.
                }
                outCont.finish()
            }
            outCont.onTermination = { _ in
                Task { await self.stop() }
            }
        }
    }

    func stop() async {
        resultTask?.cancel()
        resultTask = nil
        inputContinuation?.finish()
        inputContinuation = nil
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        try? await analyzer?.finalizeAndFinishThroughEndOfInput()
        analyzer = nil
        transcriber = nil
    }

    private func handleBuffer(_ buffer: AVAudioPCMBuffer, targetFormat: AVAudioFormat) {
        guard let converted = try? converter.convert(buffer, to: targetFormat) else { return }
        inputContinuation?.yield(AnalyzerInput(buffer: converted))
    }

    private func requestSpeechAuthorization() async -> SFSpeechRecognizerAuthorizationStatus {
        let current = SFSpeechRecognizer.authorizationStatus()
        guard current == .notDetermined else { return current }
        return await withCheckedContinuation { cont in
            SFSpeechRecognizer.requestAuthorization { status in
                cont.resume(returning: status)
            }
        }
    }

    private func requestMicAuthorization() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return true
        case .notDetermined:
            return await withCheckedContinuation { cont in
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    cont.resume(returning: granted)
                }
            }
        default:
            return false
        }
    }
}

/// On-device offline transcription of a local audio file via macOS 26 SpeechAnalyzer.
@available(macOS 26.0, *)
func transcribeAudioFileOnDevice(
    path: String,
    localeIdentifier: String = "en_US"
) async throws -> (text: String, latencyMs: Double) {
    let started = DispatchTime.now().uptimeNanoseconds
    let url = URL(fileURLWithPath: path)
    guard FileManager.default.fileExists(atPath: url.path) else {
        throw SpeechPipeError.invalidFile
    }
    let currentAuth = SFSpeechRecognizer.authorizationStatus()
    if currentAuth == .denied || currentAuth == .restricted {
        throw SpeechPipeError.authorizationDenied
    }
    let audioFile: AVAudioFile
    do {
        audioFile = try AVAudioFile(forReading: url)
    } catch {
        throw SpeechPipeError.invalidFile
    }

    let module = SpeechTranscriber(
        locale: Locale(identifier: localeIdentifier),
        transcriptionOptions: [],
        reportingOptions: [],
        attributeOptions: []
    )
    let analyzer = SpeechAnalyzer(modules: [module])

    let collector = Task<String, Error> {
        var chunks: [String] = []
        for try await result in module.results {
            if result.isFinal {
                let s = String(result.text.characters).trimmingCharacters(in: .whitespacesAndNewlines)
                if !s.isEmpty { chunks.append(s) }
            }
        }
        return chunks.joined(separator: " ")
    }

    do {
        try await analyzer.start(inputAudioFile: audioFile, finishAfterFile: true)
        let text = try await collector.value
        let elapsed = Double(DispatchTime.now().uptimeNanoseconds - started) / 1_000_000.0
        return (text, elapsed)
    } catch {
        collector.cancel()
        throw SpeechPipeError.transcriptionFailed
    }
}
