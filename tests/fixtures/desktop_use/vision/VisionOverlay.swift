import AppKit
import CoreGraphics
import Foundation

enum HachiOrbState: String, Codable, Sendable {
    case idle
    case heard
    case thinking
    case acting
    case speaking
    case stopped

    var label: String {
        switch self {
        case .idle:     return "HACHI · listening"
        case .heard:    return "heard"
        case .thinking: return "thinking..."
        case .acting:   return "acting (Esc×2 stop)"
        case .speaking: return "speaking..."
        case .stopped:  return "stopped"
        }
    }
}

private func orbRGB(_ value: UInt32, _ alpha: CGFloat = 1.0) -> NSColor {
    NSColor(
        calibratedRed: CGFloat((value >> 16) & 0xFF) / 255.0,
        green: CGFloat((value >> 8) & 0xFF) / 255.0,
        blue: CGFloat(value & 0xFF) / 255.0,
        alpha: alpha
    )
}

/// Catmull-Rom smooth organic blob path (ported from JARVIS Aurora).
private func auroraBlobPath(
    center: NSPoint,
    radius: CGFloat,
    phase: CGFloat,
    wobble: CGFloat,
    count: Int = 18
) -> NSBezierPath {
    var points: [NSPoint] = []
    points.reserveCapacity(count)
    for i in 0..<count {
        let t = 2.0 * CGFloat.pi * CGFloat(i) / CGFloat(count)
        let noise = sin(t * 3.0 + phase) * 0.45
            + sin(t * 5.0 - phase * 1.3) * 0.30
            + sin(t * 2.0 + phase * 0.7) * 0.25
        let r = radius * (1.0 + wobble * noise)
        points.append(NSPoint(x: center.x + cos(t) * r, y: center.y + sin(t) * r))
    }
    let path = NSBezierPath()
    path.move(to: points[0])
    for i in 0..<count {
        let p0 = points[(i - 1 + count) % count]
        let p1 = points[i]
        let p2 = points[(i + 1) % count]
        let p3 = points[(i + 2) % count]
        let c1 = NSPoint(x: p1.x + (p2.x - p0.x) / 6.0, y: p1.y + (p2.y - p0.y) / 6.0)
        let c2 = NSPoint(x: p2.x - (p3.x - p1.x) / 6.0, y: p2.y - (p3.y - p1.y) / 6.0)
        path.curve(to: p2, controlPoint1: c1, controlPoint2: c2)
    }
    path.close()
    return path
}

@MainActor
private final class NonActivatingPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

/// Draggable, non-activating organic Aurora orb with live mic pulse and transcript caption.
@MainActor
private final class AuroraOrbView: NSView {
    var orbState: HachiOrbState = .idle {
        didSet {
            if orbState != oldValue {
                flash = 1.0
                needsDisplay = true
            }
        }
    }
    var caption: String = "" {
        didSet { needsDisplay = true }
    }
    private var micLevel: CGFloat = 0
    private var phase: CGFloat = 0
    private var flash: CGFloat = 0
    private var timer: Timer?
    private var dragging = false
    private var dragStart = NSPoint.zero
    private var windowStart = NSPoint.zero

    private static let positionPath = NSString(string: "~/.config/hachi-aurora-position").expandingTildeInPath

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) unavailable") }

    func startAnimating() {
        guard timer == nil else { return }
        let t = Timer.scheduledTimer(withTimeInterval: 1.0 / 30.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.tick()
            }
        }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    func stopAnimating() {
        timer?.invalidate()
        timer = nil
    }

    func updateMicLevel(_ raw: Double) {
        let clamped = min(1.0, max(0.0, CGFloat(raw)))
        micLevel = micLevel * 0.65 + clamped * 0.35
    }

    static func savedOrigin(width: CGFloat) -> NSPoint {
        if let text = try? String(contentsOfFile: positionPath, encoding: .utf8),
           let comma = text.firstIndex(of: ","),
           let x = Double(text[..<comma]),
           let y = Double(text[text.index(after: comma)...])
        {
            return NSPoint(x: CGFloat(x), y: CGFloat(y))
        }
        let screen = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        return NSPoint(x: screen.maxX - width - 24, y: screen.minY + 24)
    }

    override func mouseDown(with event: NSEvent) {
        dragging = true
        dragStart = convert(event.locationInWindow, from: nil)
        windowStart = window?.frame.origin ?? .zero
    }

    override func mouseDragged(with event: NSEvent) {
        guard dragging else { return }
        let p = convert(event.locationInWindow, from: nil)
        window?.setFrameOrigin(NSPoint(
            x: windowStart.x + (p.x - dragStart.x),
            y: windowStart.y + (p.y - dragStart.y)
        ))
    }

    override func mouseUp(with event: NSEvent) {
        guard dragging else { return }
        dragging = false
        if let origin = window?.frame.origin {
            let dir = (Self.positionPath as NSString).deletingLastPathComponent
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            try? "\(origin.x),\(origin.y)".write(toFile: Self.positionPath, atomically: true, encoding: .utf8)
        }
    }

    private func tick() {
        phase += 0.055
        flash *= 0.92
        needsDisplay = true
    }

    private func palette() -> [NSColor] {
        switch orbState {
        case .idle:     return [orbRGB(0x2E7BFF), orbRGB(0x22D3EE), orbRGB(0x7C5CFF)]
        case .heard:    return [orbRGB(0x38BDF8), orbRGB(0x67E8F9), orbRGB(0xA78BFA)]
        case .thinking: return [orbRGB(0x7C3AED), orbRGB(0xC084FC), orbRGB(0x4F46E5)]
        case .acting:   return [orbRGB(0xF59E0B), orbRGB(0xFB923C), orbRGB(0xFDE047)]
        case .speaking: return [orbRGB(0x10B981), orbRGB(0x34D399), orbRGB(0x6EE7B7)]
        case .stopped:  return [orbRGB(0x64748B), orbRGB(0x94A3B8), orbRGB(0x475569)]
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }

        let orbSide: CGFloat = 132
        let centre = NSPoint(x: bounds.midX, y: bounds.height - orbSide / 2 + 4)
        let level = min(1.0, micLevel + flash * 0.35)
        let breathe = 0.045 * sin(phase * 0.8)
        let activePulse = (orbState == .thinking || orbState == .acting)
            ? 0.05 * (0.5 + 0.5 * sin(phase * 2.4))
            : 0
        let radius = orbSide * 0.275 * (1.0 + breathe + activePulse + level * 0.20)
        let colors = palette()

        ctx.saveGState()
        ctx.setShadow(
            offset: .zero,
            blur: 14 + level * 18,
            color: colors[0].withAlphaComponent(0.6).cgColor
        )
        let core = auroraBlobPath(center: centre, radius: radius, phase: phase, wobble: 0.07 + level * 0.20)
        colors[0].withAlphaComponent(0.95).setFill()
        core.fill()
        ctx.restoreGState()

        for i in 0..<colors.count {
            let angle = phase * (0.40 + 0.15 * CGFloat(i)) + CGFloat(i) * 2.1
            let dist = radius * (0.28 + 0.10 * CGFloat(i))
            let lobeCenter = NSPoint(x: centre.x + cos(angle) * dist, y: centre.y + sin(angle) * dist)
            let lobe = auroraBlobPath(
                center: lobeCenter,
                radius: radius * (0.88 - 0.11 * CGFloat(i)),
                phase: phase * (1.1 + 0.2 * CGFloat(i)) + CGFloat(i) * 1.7,
                wobble: 0.10 + level * 0.16
            )
            let grad = NSGradient(colors: [
                colors[i].withAlphaComponent(0.88),
                colors[(i + 1) % colors.count].withAlphaComponent(0.10),
            ])
            NSGraphicsContext.current?.compositingOperation = .screen
            grad?.draw(in: lobe, angle: phase * 24 + CGFloat(i) * 110)
        }
        NSGraphicsContext.current?.compositingOperation = .sourceOver

        let heart = auroraBlobPath(
            center: centre,
            radius: radius * (0.42 + level * 0.10),
            phase: -phase * 0.8,
            wobble: 0.12
        )
        colors[2].withAlphaComponent(0.92).setFill()
        heart.fill()

        let ring = auroraBlobPath(
            center: centre,
            radius: radius * 1.22,
            phase: -phase * 0.55,
            wobble: 0.045 + level * 0.08
        )
        colors[1].withAlphaComponent(0.45 + level * 0.35).setStroke()
        ring.lineWidth = 1.3
        ring.stroke()

        let label = orbState.label as NSString
        let labelAttrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 10, weight: .medium),
            .foregroundColor: colors[1].withAlphaComponent(0.88),
        ]
        let labelSize = label.size(withAttributes: labelAttrs)
        label.draw(
            at: NSPoint(x: bounds.midX - labelSize.width / 2, y: bounds.height - orbSide + 4),
            withAttributes: labelAttrs
        )

        if !caption.isEmpty {
            let trimmed = caption.count > 44 ? "..." + String(caption.suffix(41)) : caption
            let capStr = trimmed as NSString
            let capAttrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 11, weight: .regular),
                .foregroundColor: NSColor.white.withAlphaComponent(0.94),
            ]
            let capSize = capStr.size(withAttributes: capAttrs)
            let pillW = min(bounds.width - 12, capSize.width + 18)
            let pillH: CGFloat = 22
            let pillRect = NSRect(x: bounds.midX - pillW / 2, y: 6, width: pillW, height: pillH)
            let pill = NSBezierPath(roundedRect: pillRect, xRadius: 11, yRadius: 11)
            NSColor.black.withAlphaComponent(0.65).setFill()
            pill.fill()
            colors[1].withAlphaComponent(0.45).setStroke()
            pill.lineWidth = 0.8
            pill.stroke()
            capStr.draw(
                in: NSRect(
                    x: pillRect.minX + 9,
                    y: pillRect.minY + (pillH - capSize.height) / 2,
                    width: pillW - 18,
                    height: capSize.height
                ),
                withAttributes: capAttrs
            )
        }
    }
}

@MainActor
private final class ArmedPillView: NSView {
    var statusText: String = "Hachi Vision · Armed (Esc×2 to stop)"

    override func draw(_ dirtyRect: NSRect) {
        let pill = NSBezierPath(roundedRect: bounds.insetBy(dx: 1, dy: 1), xRadius: 14, yRadius: 14)
        NSColor(calibratedRed: 0.08, green: 0.11, blue: 0.16, alpha: 0.86).setFill()
        pill.fill()

        NSColor(calibratedRed: 0.25, green: 0.60, blue: 1.0, alpha: 0.75).setStroke()
        pill.lineWidth = 1.2
        pill.stroke()

        let dotRect = NSRect(x: 12, y: (bounds.height - 8) / 2, width: 8, height: 8)
        NSColor(calibratedRed: 0.20, green: 0.85, blue: 0.48, alpha: 1.0).setFill()
        NSBezierPath(ovalIn: dotRect).fill()

        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
            .foregroundColor: NSColor.white,
        ]
        NSAttributedString(string: statusText, attributes: attrs).draw(
            at: NSPoint(x: 26, y: (bounds.height - 15) / 2)
        )
    }
}

@MainActor
private final class ClickReticleView: NSView {
    override func draw(_ dirtyRect: NSRect) {
        let outer = NSBezierPath(ovalIn: bounds.insetBy(dx: 4, dy: 4))
        NSColor(calibratedRed: 0.12, green: 0.56, blue: 1.0, alpha: 0.22).setFill()
        outer.fill()
        NSColor(calibratedRed: 0.12, green: 0.56, blue: 1.0, alpha: 0.95).setStroke()
        outer.lineWidth = 2.5
        outer.stroke()

        let inner = NSBezierPath(ovalIn: bounds.insetBy(dx: 15, dy: 15))
        NSColor.white.setFill()
        inner.fill()
    }
}

@MainActor
private final class StatusBarMenuTarget: NSObject {
    var onToggleOrb: (() -> Void)?
    var onResume: (() -> Void)?
    var onStop: (() -> Void)?

    @objc func toggleOrb() { onToggleOrb?() }
    @objc func resumeSession() { onResume?() }
    @objc func stopSession() { onStop?() }
}

/// Non-activating transparent HUD combining click reticles, armed pill, and the
/// JARVIS-inspired Aurora Orb + macOS Menu Bar NSStatusItem without stealing focus.
@MainActor
final class VisionOverlayHUD {
    private var pillPanel: NSPanel?
    private var reticlePanel: NSPanel?
    private var orbPanel: NSPanel?
    private var orbView: AuroraOrbView?
    private var statusItem: NSStatusItem?
    private var menuTarget: StatusBarMenuTarget?
    private var hideReticleWorkItem: DispatchWorkItem?
    private var enabled = false
    private var orbVisible = false
    private(set) var currentState: HachiOrbState = .idle
    var onUserResumeRequested: (() -> Void)?
    var onUserStopRequested: (() -> Void)?

    func enable(label: String = "Hachi Vision · Armed (Esc×2 to stop)", showAuroraOrb: Bool = false) {
        if !enabled {
            let app = NSApplication.shared
            if app.activationPolicy() == .prohibited {
                app.setActivationPolicy(.accessory)
            }
            enabled = true
        }
        guard let screen = NSScreen.main ?? NSScreen.screens.first else { return }
        let width: CGFloat = 276
        let height: CGFloat = 28
        let rect = NSRect(
            x: screen.frame.midX - width / 2,
            y: screen.visibleFrame.maxY - height - 8,
            width: width,
            height: height
        )
        let panel: NSPanel
        if let existing = pillPanel {
            panel = existing
            panel.setFrame(rect, display: true)
        } else {
            panel = makeNonActivatingPanel(rect: rect, clickThrough: true)
            let view = ArmedPillView(frame: NSRect(origin: .zero, size: rect.size))
            view.statusText = label
            panel.contentView = view
            pillPanel = panel
        }
        if let pillView = panel.contentView as? ArmedPillView {
            pillView.statusText = label
            pillView.needsDisplay = true
        }
        panel.orderFrontRegardless()
        if showAuroraOrb {
            enableAuroraOrb()
        }
    }

    func enableAuroraOrb(showStatusItem: Bool = true) {
        let app = NSApplication.shared
        if app.activationPolicy() == .prohibited {
            app.setActivationPolicy(.accessory)
        }
        let winW: CGFloat = 248
        let winH: CGFloat = 164
        if orbPanel == nil {
            let origin = AuroraOrbView.savedOrigin(width: winW)
            let rect = NSRect(origin: origin, size: NSSize(width: winW, height: winH))
            let panel = makeNonActivatingPanel(rect: rect, clickThrough: false)
            let view = AuroraOrbView(frame: NSRect(origin: .zero, size: rect.size))
            panel.contentView = view
            orbPanel = panel
            orbView = view
        }
        orbView?.startAnimating()
        orbPanel?.orderFrontRegardless()
        orbVisible = true

        if showStatusItem, statusItem == nil {
            let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
            item.button?.title = "◉"
            item.button?.toolTip = "Hachi Desktop & Voice"
            let target = StatusBarMenuTarget()
            target.onToggleOrb = { [weak self] in self?.toggleAuroraOrb() }
            target.onResume = { [weak self] in
                self?.setState(.idle, caption: "Resumed")
                self?.onUserResumeRequested?()
            }
            target.onStop = { [weak self] in
                self?.setState(.stopped, caption: "Stopped by menu")
                self?.onUserStopRequested?()
            }
            let menu = NSMenu()
            let toggleItem = NSMenuItem(
                title: "Hide / Show Hachi Orb",
                action: #selector(StatusBarMenuTarget.toggleOrb),
                keyEquivalent: ""
            )
            toggleItem.target = target
            menu.addItem(toggleItem)
            let resumeItem = NSMenuItem(
                title: "Resume Desktop Session",
                action: #selector(StatusBarMenuTarget.resumeSession),
                keyEquivalent: ""
            )
            resumeItem.target = target
            menu.addItem(resumeItem)
            let stopItem = NSMenuItem(
                title: "Stop Desktop Session",
                action: #selector(StatusBarMenuTarget.stopSession),
                keyEquivalent: ""
            )
            stopItem.target = target
            menu.addItem(stopItem)
            item.menu = menu
            statusItem = item
            menuTarget = target
        }
    }

    func toggleAuroraOrb() {
        orbVisible.toggle()
        if orbVisible {
            orbView?.startAnimating()
            orbPanel?.orderFrontRegardless()
        } else {
            orbView?.stopAnimating()
            orbPanel?.orderOut(nil)
        }
    }

    func setState(_ state: HachiOrbState, caption: String? = nil, micLevel: Double? = nil) {
        currentState = state
        orbView?.orbState = state
        if let caption {
            orbView?.caption = caption
        }
        if let micLevel {
            orbView?.updateMicLevel(micLevel)
        }
        statusItem?.button?.toolTip = "Hachi · \(state.label)"
    }

    func updateMicLevel(_ level: Double) {
        orbView?.updateMicLevel(level)
    }

    func flashClickReticle(atDesktopPoint cgPoint: CGPoint) {
        guard enabled else { return }
        if orbView != nil {
            setState(.acting)
        }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        let size: CGFloat = 38
        let appKitY = primaryHeight - cgPoint.y
        let rect = NSRect(x: cgPoint.x - size / 2, y: appKitY - size / 2, width: size, height: size)
        let panel: NSPanel
        if let existing = reticlePanel {
            panel = existing
            panel.setFrame(rect, display: true)
        } else {
            panel = makeNonActivatingPanel(rect: rect, clickThrough: true)
            panel.contentView = ClickReticleView(frame: NSRect(origin: .zero, size: rect.size))
            reticlePanel = panel
        }
        panel.orderFrontRegardless()
        hideReticleWorkItem?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.reticlePanel?.orderOut(nil)
        }
        hideReticleWorkItem = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: work)
    }

    func disable() {
        hideReticleWorkItem?.cancel()
        hideReticleWorkItem = nil
        reticlePanel?.orderOut(nil)
        pillPanel?.orderOut(nil)
        orbView?.stopAnimating()
        orbPanel?.orderOut(nil)
        if let item = statusItem {
            NSStatusBar.system.removeStatusItem(item)
            statusItem = nil
        }
        menuTarget = nil
        orbVisible = false
        enabled = false
    }

    private func makeNonActivatingPanel(rect: NSRect, clickThrough: Bool) -> NSPanel {
        let panel = NonActivatingPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = clickThrough
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        return panel
    }
}
