import AppKit
import Carbon
import CoreGraphics
import Foundation
import os

let hachiSyntheticEventTag: Int64 = 0x4841_4348

enum MouseButtonKind: String, Codable {
    case left
    case right
    case double
}

func systemSecureInputEnabled() -> Bool {
    IsSecureEventInputEnabled()
}

/// Watches for physical human mouse/keyboard events and trips an interrupt flag.
/// Synthetic events stamped with `hachiSyntheticEventTag` are ignored.
final class PhysicalInputMonitor: @unchecked Sendable {
    private struct State {
        var armed = false
        var interrupted = false
        var lastEscNs: UInt64 = 0
        var lastSyntheticNs: UInt64 = 0
        var lastSyntheticPoint: CGPoint?
        var previousSyntheticPoint: CGPoint?
    }

    private let state = OSAllocatedUnfairLock(initialState: State())
    private var tapThread: Thread?
    private var runLoop: CFRunLoop?
    private var eventTap: CFMachPort?

    func start() {
        guard tapThread == nil else { return }
        let mask: CGEventMask = (1 << CGEventType.mouseMoved.rawValue)
            | (1 << CGEventType.leftMouseDown.rawValue)
            | (1 << CGEventType.rightMouseDown.rawValue)
            | (1 << CGEventType.keyDown.rawValue)
            | (1 << CGEventType.scrollWheel.rawValue)

        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .listenOnly,
            eventsOfInterest: mask,
            callback: { _, type, event, userInfo in
                guard let userInfo else { return Unmanaged.passUnretained(event) }
                let monitor = Unmanaged<PhysicalInputMonitor>.fromOpaque(userInfo).takeUnretainedValue()
                if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
                    if let port = monitor.eventTap {
                        CGEvent.tapEnable(tap: port, enable: true)
                    }
                    return Unmanaged.passUnretained(event)
                }
                let tag = event.getIntegerValueField(.eventSourceUserData)
                if tag != hachiSyntheticEventTag {
                    if type == .keyDown,
                       event.getIntegerValueField(.keyboardEventKeycode) == Int64(kVK_Escape)
                    {
                        monitor.recordEscapePress()
                    } else if type == .mouseMoved {
                        monitor.recordMouseMove(at: event.location)
                    } else {
                        monitor.recordPhysicalEvent()
                    }
                }
                return Unmanaged.passUnretained(event)
            },
            userInfo: selfPtr
        ) else {
            return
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
        thread.name = "org.opengigantic.hachi.vision.physical-input"
        tapThread = thread
        thread.start()
        _ = ready.wait(timeout: .now() + 0.5)
    }

    func stop() {
        disarm()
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

    func arm() {
        state.withLock { s in
            s.interrupted = false
            s.armed = true
        }
    }

    func disarm() {
        state.withLock { s in
            s.armed = false
        }
    }

    var isInterrupted: Bool {
        state.withLock { $0.interrupted }
    }

    func clearInterrupt() {
        state.withLock { s in
            s.interrupted = false
        }
    }

    func noteSyntheticEvent(at point: CGPoint? = nil) {
        let now = DispatchTime.now().uptimeNanoseconds
        state.withLock { s in
            s.lastSyntheticNs = now
            if let point {
                if let current = s.lastSyntheticPoint,
                   hypot(current.x - point.x, current.y - point.y) > 4.0
                {
                    s.previousSyntheticPoint = current
                }
                s.lastSyntheticPoint = point
            }
        }
    }

    func simulatePhysicalInput() {
        recordPhysicalEvent()
    }

    func simulateDoubleEsc() {
        recordEscapePress()
        recordEscapePress()
    }

    private func recordEscapePress() {
        let now = DispatchTime.now().uptimeNanoseconds
        state.withLock { s in
            if s.armed {
                s.interrupted = true
            }
            if s.lastEscNs > 0 && (now - s.lastEscNs) <= 1_000_000_000 {
                s.interrupted = true
                s.lastEscNs = 0
            } else {
                s.lastEscNs = now
            }
        }
    }

    private func recordMouseMove(at location: CGPoint) {
        let now = DispatchTime.now().uptimeNanoseconds
        state.withLock { s in
            guard s.armed else { return }
            // Ignore macOS-synthesized follow-up mouseMoved events within 360 ms of our own
            // posted events / CGWarpMouseCursorPosition suppression interval, or sub-18 pt
            // trackpad micro-jitter around either our click target or restored user cursor.
            if s.lastSyntheticNs > 0 && (now - s.lastSyntheticNs) < 360_000_000 {
                return
            }
            for anchor in [s.lastSyntheticPoint, s.previousSyntheticPoint].compactMap({ $0 }) {
                if hypot(location.x - anchor.x, location.y - anchor.y) < 18.0 {
                    return
                }
            }
            s.interrupted = true
        }
    }

    private func recordPhysicalEvent() {
        let now = DispatchTime.now().uptimeNanoseconds
        state.withLock { s in
            guard s.armed else { return }
            if s.lastSyntheticNs > 0 && (now - s.lastSyntheticNs) < 120_000_000 {
                return
            }
            s.interrupted = true
        }
    }
}

/// Stateful Quartz input emitter that tracks held mouse buttons and modifiers
/// and guarantees clean release on exit or human preemption.
@MainActor
final class StatefulQuartzExecutor {
    private var heldButton: CGMouseButton?
    private var heldPosition: CGPoint?
    private var heldModifiers: CGEventFlags = []
    private var savedUserCursor: CGPoint?
    var preserveUserCursor: Bool = true
    var onSyntheticEvent: ((CGPoint?) -> Void)?
    var onCursorStep: ((CGPoint) -> Void)?

    private func rememberUserCursorIfNeeded() {
        guard preserveUserCursor, savedUserCursor == nil else { return }
        savedUserCursor = CGEvent(source: nil)?.location
    }

    func restoreSavedUserCursor() {
        guard preserveUserCursor, let saved = savedUserCursor else { return }
        savedUserCursor = nil
        onSyntheticEvent?(saved)
        CGWarpMouseCursorPosition(saved)
        onSyntheticEvent?(saved)
    }

    var hasHeldInput: Bool {
        heldButton != nil || !heldModifiers.isEmpty
    }

    func releaseAll() {
        if let button = heldButton {
            let pos = heldPosition ?? CGPoint.zero
            let upType: CGEventType = (button == .right) ? .rightMouseUp : .leftMouseUp
            if let up = makeMouseEvent(type: upType, at: pos, button: button) {
                up.post(tap: .cghidEventTap)
            }
            heldButton = nil
            heldPosition = nil
        }
        if !heldModifiers.isEmpty {
            if let flags = CGEvent(source: nil) {
                flags.type = .flagsChanged
                flags.flags = []
                stamp(flags)
                flags.post(tap: .cghidEventTap)
            }
            heldModifiers = []
        }
    }

    func move(to point: CGPoint) throws {
        rememberUserCursorIfNeeded()
        let start = CGEvent(source: nil)?.location ?? point
        let dx = point.x - start.x
        let dy = point.y - start.y
        let dist = hypot(dx, dy)
        // Smooth interpolated hover travel keeps cascading menus and suboptions open
        // instead of teleporting directly over intermediate menu items.
        if dist > 8.0 {
            let steps = min(14, max(5, Int((dist / 48.0).rounded(.up))))
            for i in 1...steps {
                let rawT = CGFloat(i) / CGFloat(steps)
                let eased = rawT * rawT * (3.0 - 2.0 * rawT)
                let stepPt = CGPoint(x: start.x + dx * eased, y: start.y + dy * eased)
                guard let moveEv = makeMouseEvent(type: .mouseMoved, at: stepPt, button: .left) else {
                    throw VisionRefusal.nativeError
                }
                moveEv.post(tap: .cghidEventTap)
                onCursorStep?(stepPt)
                usleep(4_500)
            }
            usleep(6_000)
            return
        }
        guard let move = makeMouseEvent(type: .mouseMoved, at: point, button: .left) else {
            throw VisionRefusal.nativeError
        }
        move.post(tap: .cghidEventTap)
        onCursorStep?(point)
        usleep(4_000)
    }

    func click(at point: CGPoint, kind: MouseButtonKind = .left) throws {
        try move(to: point)
        let button: CGMouseButton = (kind == .right) ? .right : .left
        let downType: CGEventType = (kind == .right) ? .rightMouseDown : .leftMouseDown
        let upType: CGEventType = (kind == .right) ? .rightMouseUp : .leftMouseUp
        let count = (kind == .double) ? 2 : 1

        for clickNum in 1...count {
            guard let down = makeMouseEvent(type: downType, at: point, button: button),
                  let up = makeMouseEvent(type: upType, at: point, button: button)
            else {
                throw VisionRefusal.nativeError
            }
            down.setIntegerValueField(.mouseEventClickState, value: Int64(clickNum))
            up.setIntegerValueField(.mouseEventClickState, value: Int64(clickNum))
            heldButton = button
            heldPosition = point
            down.post(tap: .cghidEventTap)
            usleep(6_000)
            up.post(tap: .cghidEventTap)
            heldButton = nil
            heldPosition = nil
            if clickNum < count {
                usleep(20_000)
            }
        }
    }

    func drag(
        from start: CGPoint,
        to end: CGPoint,
        steps: Int = 12,
        isInterrupted: () -> Bool
    ) throws {
        try move(to: start)
        guard let down = makeMouseEvent(type: .leftMouseDown, at: start, button: .left) else {
            throw VisionRefusal.nativeError
        }
        heldButton = .left
        heldPosition = start
        down.post(tap: .cghidEventTap)
        usleep(10_000)

        let count = max(1, steps)
        for step in 1...count {
            if isInterrupted() {
                releaseAll()
                throw VisionRefusal.userInterrupted
            }
            let t = CGFloat(step) / CGFloat(count)
            let pt = CGPoint(
                x: start.x + (end.x - start.x) * t,
                y: start.y + (end.y - start.y) * t
            )
            guard let dragEv = makeMouseEvent(type: .leftMouseDragged, at: pt, button: .left) else {
                releaseAll()
                throw VisionRefusal.nativeError
            }
            heldPosition = pt
            dragEv.post(tap: .cghidEventTap)
            onCursorStep?(pt)
            usleep(8_000)
        }

        if isInterrupted() {
            releaseAll()
            throw VisionRefusal.userInterrupted
        }
        guard let up = makeMouseEvent(type: .leftMouseUp, at: end, button: .left) else {
            releaseAll()
            throw VisionRefusal.nativeError
        }
        up.post(tap: .cghidEventTap)
        heldButton = nil
        heldPosition = nil
    }

    func scroll(at point: CGPoint, deltaX: Int32, deltaY: Int32) throws {
        try move(to: point)
        guard let ev = CGEvent(
            scrollWheelEvent2Source: nil,
            units: .pixel,
            wheelCount: 2,
            wheel1: deltaY,
            wheel2: deltaX,
            wheel3: 0
        ) else {
            throw VisionRefusal.nativeError
        }
        stamp(ev)
        ev.post(tap: .cghidEventTap)
        usleep(10_000)
    }

    func typeText(
        _ text: String,
        isSecureInput: () -> Bool,
        isInterrupted: () -> Bool
    ) throws {
        if isSecureInput() {
            throw VisionRefusal.secureInputActive
        }
        releaseAll()
        let utf16 = Array(text.utf16)
        guard !utf16.isEmpty else {
            throw VisionRefusal.invalidRequest
        }
        var offset = 0
        let chunkSize = 16
        while offset < utf16.count {
            if isInterrupted() {
                releaseAll()
                throw VisionRefusal.userInterrupted
            }
            if isSecureInput() {
                throw VisionRefusal.secureInputActive
            }
            let end = min(utf16.count, offset + chunkSize)
            let chunk = Array(utf16[offset..<end])
            guard let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true),
                  let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false)
            else {
                throw VisionRefusal.nativeError
            }
            chunk.withUnsafeBufferPointer { buf in
                guard let base = buf.baseAddress else { return }
                down.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: base)
                up.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: base)
            }
            stamp(down)
            stamp(up)
            down.post(tap: .cghidEventTap)
            usleep(6_000)
            up.post(tap: .cghidEventTap)
            usleep(8_000)
            offset = end
        }
    }

    /// Pastes exact text via Cmd+V while saving and restoring the user's NSPasteboard,
    /// avoiding macOS Cocoa auto-correct and period-substitution mangling.
    func pasteText(
        _ text: String,
        isSecureInput: () -> Bool,
        isInterrupted: () -> Bool
    ) throws {
        if isSecureInput() {
            throw VisionRefusal.secureInputActive
        }
        if isInterrupted() {
            releaseAll()
            throw VisionRefusal.userInterrupted
        }
        guard !text.isEmpty else {
            throw VisionRefusal.invalidRequest
        }

        let pb = NSPasteboard.general
        let saved: [[NSPasteboard.PasteboardType: Data]] = (pb.pasteboardItems ?? []).map { item in
            var dict: [NSPasteboard.PasteboardType: Data] = [:]
            for type in item.types {
                if let data = item.data(forType: type) {
                    dict[type] = data
                }
            }
            return dict
        }
        defer {
            pb.clearContents()
            if !saved.isEmpty {
                let restored: [NSPasteboardItem] = saved.map { dict in
                    let item = NSPasteboardItem()
                    for (type, data) in dict {
                        item.setData(data, forType: type)
                    }
                    return item
                }
                pb.writeObjects(restored)
            }
        }

        pb.clearContents()
        guard pb.setString(text, forType: .string) else {
            throw VisionRefusal.nativeError
        }
        usleep(4_000)
        try hotkey("cmd+v", isSecureInput: isSecureInput, isInterrupted: isInterrupted)
        // Give the target app time to read NSPasteboard before restoring the user's clipboard.
        usleep(35_000)
    }

    func hotkey(
        _ combo: String,
        isSecureInput: () -> Bool,
        isInterrupted: () -> Bool
    ) throws {
        if isSecureInput() {
            throw VisionRefusal.secureInputActive
        }
        if isInterrupted() {
            releaseAll()
            throw VisionRefusal.userInterrupted
        }
        let parsed = try parseHotkey(combo)
        releaseAll()
        defer { releaseAll() }

        guard let down = CGEvent(keyboardEventSource: nil, virtualKey: parsed.keyCode, keyDown: true),
              let up = CGEvent(keyboardEventSource: nil, virtualKey: parsed.keyCode, keyDown: false)
        else {
            throw VisionRefusal.nativeError
        }
        down.flags = parsed.modifiers
        up.flags = parsed.modifiers
        stamp(down)
        stamp(up)
        heldModifiers = parsed.modifiers
        down.post(tap: .cghidEventTap)
        usleep(6_000)
        up.post(tap: .cghidEventTap)
        usleep(6_000)
    }

    private func makeMouseEvent(type: CGEventType, at point: CGPoint, button: CGMouseButton) -> CGEvent? {
        guard let ev = CGEvent(
            mouseEventSource: nil,
            mouseType: type,
            mouseCursorPosition: point,
            mouseButton: button
        ) else {
            return nil
        }
        stamp(ev, at: point)
        return ev
    }

    private func stamp(_ event: CGEvent, at point: CGPoint? = nil) {
        event.setIntegerValueField(.eventSourceUserData, value: hachiSyntheticEventTag)
        onSyntheticEvent?(point)
    }
}

private struct ParsedHotkey {
    let keyCode: CGKeyCode
    let modifiers: CGEventFlags
}

private func parseHotkey(_ combo: String) throws -> ParsedHotkey {
    let parts = combo
        .split(separator: "+")
        .map { $0.trimmingCharacters(in: .whitespaces).lowercased() }
        .filter { !$0.isEmpty }
    guard let keyToken = parts.last else {
        throw VisionRefusal.invalidRequest
    }
    var flags: CGEventFlags = []
    for mod in parts.dropLast() {
        switch mod {
        case "cmd", "command", "meta": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "alt", "opt", "option": flags.insert(.maskAlternate)
        case "ctrl", "control": flags.insert(.maskControl)
        default: throw VisionRefusal.invalidRequest
        }
    }
    guard let code = ansiKeyCode(for: keyToken) else {
        throw VisionRefusal.invalidRequest
    }
    return ParsedHotkey(keyCode: code, modifiers: flags)
}

private func ansiKeyCode(for token: String) -> CGKeyCode? {
    let table: [String: CGKeyCode] = [
        "a": CGKeyCode(kVK_ANSI_A), "b": CGKeyCode(kVK_ANSI_B), "c": CGKeyCode(kVK_ANSI_C),
        "d": CGKeyCode(kVK_ANSI_D), "e": CGKeyCode(kVK_ANSI_E), "f": CGKeyCode(kVK_ANSI_F),
        "g": CGKeyCode(kVK_ANSI_G), "h": CGKeyCode(kVK_ANSI_H), "i": CGKeyCode(kVK_ANSI_I),
        "j": CGKeyCode(kVK_ANSI_J), "k": CGKeyCode(kVK_ANSI_K), "l": CGKeyCode(kVK_ANSI_L),
        "m": CGKeyCode(kVK_ANSI_M), "n": CGKeyCode(kVK_ANSI_N), "o": CGKeyCode(kVK_ANSI_O),
        "p": CGKeyCode(kVK_ANSI_P), "q": CGKeyCode(kVK_ANSI_Q), "r": CGKeyCode(kVK_ANSI_R),
        "s": CGKeyCode(kVK_ANSI_S), "t": CGKeyCode(kVK_ANSI_T), "u": CGKeyCode(kVK_ANSI_U),
        "v": CGKeyCode(kVK_ANSI_V), "w": CGKeyCode(kVK_ANSI_W), "x": CGKeyCode(kVK_ANSI_X),
        "y": CGKeyCode(kVK_ANSI_Y), "z": CGKeyCode(kVK_ANSI_Z),
        "0": CGKeyCode(kVK_ANSI_0), "1": CGKeyCode(kVK_ANSI_1), "2": CGKeyCode(kVK_ANSI_2),
        "3": CGKeyCode(kVK_ANSI_3), "4": CGKeyCode(kVK_ANSI_4), "5": CGKeyCode(kVK_ANSI_5),
        "6": CGKeyCode(kVK_ANSI_6), "7": CGKeyCode(kVK_ANSI_7), "8": CGKeyCode(kVK_ANSI_8),
        "9": CGKeyCode(kVK_ANSI_9),
        "return": CGKeyCode(kVK_Return), "enter": CGKeyCode(kVK_Return),
        "tab": CGKeyCode(kVK_Tab), "space": CGKeyCode(kVK_Space),
        "backspace": CGKeyCode(kVK_Delete), "delete": CGKeyCode(kVK_ForwardDelete),
        "escape": CGKeyCode(kVK_Escape), "esc": CGKeyCode(kVK_Escape),
        "left": CGKeyCode(kVK_LeftArrow), "right": CGKeyCode(kVK_RightArrow),
        "up": CGKeyCode(kVK_UpArrow), "down": CGKeyCode(kVK_DownArrow),
        "pageup": CGKeyCode(kVK_PageUp), "page_up": CGKeyCode(kVK_PageUp),
        "pagedown": CGKeyCode(kVK_PageDown), "page_down": CGKeyCode(kVK_PageDown),
        "home": CGKeyCode(kVK_Home), "end": CGKeyCode(kVK_End),
        "f1": CGKeyCode(kVK_F1), "f2": CGKeyCode(kVK_F2), "f3": CGKeyCode(kVK_F3),
        "f4": CGKeyCode(kVK_F4), "f5": CGKeyCode(kVK_F5), "f6": CGKeyCode(kVK_F6),
        "f7": CGKeyCode(kVK_F7), "f8": CGKeyCode(kVK_F8), "f9": CGKeyCode(kVK_F9),
        "f10": CGKeyCode(kVK_F10), "f11": CGKeyCode(kVK_F11), "f12": CGKeyCode(kVK_F12),
        "-": CGKeyCode(kVK_ANSI_Minus), "=": CGKeyCode(kVK_ANSI_Equal),
        ".": CGKeyCode(kVK_ANSI_Period), ",": CGKeyCode(kVK_ANSI_Comma),
        "/": CGKeyCode(kVK_ANSI_Slash),
    ]
    return table[token]
}
