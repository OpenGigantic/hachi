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

private struct LiquidGlassRipple {
    let center: NSPoint
    var age: CGFloat = 0
    let duration: CGFloat = 0.48
    let color: NSColor
}

private struct LiquidGlassInspectBox {
    let rect: NSRect
    var age: CGFloat = 0
    let duration: CGFloat = 0.75
}

/// Full-display click-through Liquid Glass toolkit:
/// 1) Translucent iridescent screen-edge Liquid Glass perimeter with specular sweep.
/// 2) Virtual Jarvis Cursor with smooth glide, luminous comet trail, and "Jarvis" pill tag.
/// 3) Expanding Liquid Glass click ripples and Retina inspect scanline frames.
@MainActor
private final class LiquidGlassCanvasView: NSView {
    var orbState: HachiOrbState = .acting {
        didSet { needsDisplay = true }
    }
    var cursorBadgeText: String = "Jarvis"
    private(set) var cursorVisible: Bool = false
    private(set) var cursorPosition: NSPoint = .zero
    private var targetPosition: NSPoint = .zero
    private var cursorTrail: [NSPoint] = []
    private var clickPressPulse: CGFloat = 0
    private var ripples: [LiquidGlassRipple] = []
    private var inspectBoxes: [LiquidGlassInspectBox] = []
    private var phase: CGFloat = 0
    private var timer: Timer?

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

    func moveCursor(to point: NSPoint, badge: String? = nil) {
        if let badge, !badge.isEmpty {
            cursorBadgeText = badge
        }
        if !cursorVisible {
            cursorVisible = true
            cursorPosition = point
            targetPosition = point
            cursorTrail = [point]
        } else {
            targetPosition = point
        }
        needsDisplay = true
    }

    func triggerClickRipple(at point: NSPoint) {
        moveCursor(to: point)
        clickPressPulse = 1.0
        ripples.append(LiquidGlassRipple(center: point, color: stateColors().0))
        if ripples.count > 6 {
            ripples.removeFirst()
        }
        needsDisplay = true
    }

    func triggerInspectBox(_ rect: NSRect) {
        inspectBoxes.append(LiquidGlassInspectBox(rect: rect))
        if inspectBoxes.count > 3 {
            inspectBoxes.removeFirst()
        }
        needsDisplay = true
    }

    private func tick() {
        let dt: CGFloat = 1.0 / 30.0
        phase += 0.045
        if cursorVisible {
            let dx = targetPosition.x - cursorPosition.x
            let dy = targetPosition.y - cursorPosition.y
            let dist = hypot(dx, dy)
            if dist > 0.75 {
                let lerp: CGFloat = 0.42
                cursorPosition = NSPoint(
                    x: cursorPosition.x + dx * lerp,
                    y: cursorPosition.y + dy * lerp
                )
                cursorTrail.append(cursorPosition)
                if cursorTrail.count > 14 {
                    cursorTrail.removeFirst()
                }
            } else {
                cursorPosition = targetPosition
                if cursorTrail.count > 1 {
                    cursorTrail.removeFirst()
                }
            }
        }
        clickPressPulse *= 0.82
        for idx in ripples.indices {
            ripples[idx].age += dt
        }
        ripples.removeAll { $0.age >= $0.duration }
        for idx in inspectBoxes.indices {
            inspectBoxes[idx].age += dt
        }
        inspectBoxes.removeAll { $0.age >= $0.duration }
        needsDisplay = true
    }

    private func stateColors() -> (NSColor, NSColor, NSColor) {
        switch orbState {
        case .idle:     return (orbRGB(0x38BDF8), orbRGB(0x22D3EE), orbRGB(0x818CF8))
        case .heard:    return (orbRGB(0x67E8F9), orbRGB(0x38BDF8), orbRGB(0xA78BFA))
        case .thinking: return (orbRGB(0x8B5CF6), orbRGB(0xC084FC), orbRGB(0x38BDF8))
        case .acting:   return (orbRGB(0x38BDF8), orbRGB(0xF59E0B), orbRGB(0xA78BFA))
        case .speaking: return (orbRGB(0x10B981), orbRGB(0x34D399), orbRGB(0x38BDF8))
        case .stopped:  return (orbRGB(0x64748B), orbRGB(0x94A3B8), orbRGB(0x475569))
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }

        let (c1, c2, c3) = stateColors()
        drawLiquidGlassBorder(ctx: ctx, primary: c1, secondary: c2, accent: c3)
        drawInspectBoxes(ctx: ctx, primary: c1, secondary: c2)
        drawRipples(ctx: ctx)
        if cursorVisible {
            drawJarvisCursor(ctx: ctx, primary: c1, secondary: c2)
        }
    }

    private func drawLiquidGlassBorder(
        ctx: CGContext,
        primary: NSColor,
        secondary: NSColor,
        accent: NSColor
    ) {
        let breath = 0.5 + 0.5 * sin(phase * 1.1)
        let cornerRadius: CGFloat = 18.0
        let outerRect = bounds.insetBy(dx: 2.5, dy: 2.5)
        let outerPath = NSBezierPath(roundedRect: outerRect, xRadius: cornerRadius, yRadius: cornerRadius)

        // Soft diffused liquid-glass outer aura along screen perimeter.
        ctx.saveGState()
        ctx.setShadow(
            offset: .zero,
            blur: 14.0 + breath * 8.0,
            color: primary.withAlphaComponent(0.55).cgColor
        )
        primary.withAlphaComponent(0.32 + 0.14 * breath).setStroke()
        outerPath.lineWidth = 6.0
        outerPath.stroke()
        ctx.restoreGState()

        // Secondary chromatic refraction rim.
        let midPath = NSBezierPath(
            roundedRect: bounds.insetBy(dx: 4.0, dy: 4.0),
            xRadius: cornerRadius - 1.5,
            yRadius: cornerRadius - 1.5
        )
        secondary.withAlphaComponent(0.52 + 0.18 * breath).setStroke()
        midPath.lineWidth = 2.4
        midPath.stroke()

        // Crisp translucent white glass specular hairline.
        let innerPath = NSBezierPath(
            roundedRect: bounds.insetBy(dx: 5.5, dy: 5.5),
            xRadius: cornerRadius - 3.0,
            yRadius: cornerRadius - 3.0
        )
        NSColor.white.withAlphaComponent(0.45 + 0.15 * breath).setStroke()
        innerPath.lineWidth = 1.0
        innerPath.stroke()

        // Animated iridescent specular sheen sweeping along top and bottom edges.
        let sweepT = (sin(phase * 0.75) + 1.0) * 0.5
        let sheenW: CGFloat = bounds.width * 0.28
        let sheenX = sweepT * (bounds.width - sheenW)
        let topSheen = NSRect(x: sheenX, y: bounds.maxY - 6.0, width: sheenW, height: 4.0)
        if let grad = NSGradient(colors: [
            NSColor.clear,
            NSColor.white.withAlphaComponent(0.72),
            accent.withAlphaComponent(0.65),
            NSColor.clear,
        ]) {
            grad.draw(in: NSBezierPath(roundedRect: topSheen, xRadius: 2, yRadius: 2), angle: 0)
            let botX = (1.0 - sweepT) * (bounds.width - sheenW)
            let botSheen = NSRect(x: botX, y: 2.0, width: sheenW, height: 4.0)
            grad.draw(in: NSBezierPath(roundedRect: botSheen, xRadius: 2, yRadius: 2), angle: 180)
        }
    }

    private func drawInspectBoxes(ctx: CGContext, primary: NSColor, secondary: NSColor) {
        for box in inspectBoxes {
            let progress = min(1.0, box.age / box.duration)
            let alpha = (1.0 - progress) * 0.92
            let path = NSBezierPath(roundedRect: box.rect, xRadius: 8, yRadius: 8)
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: 10, color: primary.withAlphaComponent(alpha * 0.7).cgColor)
            primary.withAlphaComponent(alpha * 0.12).setFill()
            path.fill()
            primary.withAlphaComponent(alpha).setStroke()
            path.lineWidth = 2.0
            path.stroke()
            ctx.restoreGState()

            // Scanning liquid-glass shimmer line traveling down the inspected crop.
            let scanY = box.rect.maxY - progress * box.rect.height
            let scanRect = NSRect(x: box.rect.minX + 2, y: scanY - 1.5, width: max(0, box.rect.width - 4), height: 3)
            secondary.withAlphaComponent(alpha * 0.85).setFill()
            NSBezierPath(roundedRect: scanRect, xRadius: 1.5, yRadius: 1.5).fill()
        }
    }

    private func drawRipples(ctx: CGContext) {
        for ripple in ripples {
            let t = min(1.0, ripple.age / ripple.duration)
            let eased = 1.0 - pow(1.0 - t, 3.0)
            let alpha = (1.0 - t)
            let r1 = 8.0 + eased * 32.0
            let r2 = 4.0 + eased * 20.0

            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: 8, color: ripple.color.withAlphaComponent(alpha * 0.7).cgColor)
            let outer = NSBezierPath(
                ovalIn: NSRect(x: ripple.center.x - r1, y: ripple.center.y - r1, width: r1 * 2, height: r1 * 2)
            )
            ripple.color.withAlphaComponent(alpha * 0.16).setFill()
            outer.fill()
            ripple.color.withAlphaComponent(alpha * 0.90).setStroke()
            outer.lineWidth = 2.2 * (1.0 - 0.5 * t)
            outer.stroke()

            let inner = NSBezierPath(
                ovalIn: NSRect(x: ripple.center.x - r2, y: ripple.center.y - r2, width: r2 * 2, height: r2 * 2)
            )
            NSColor.white.withAlphaComponent(alpha * 0.85).setStroke()
            inner.lineWidth = 1.2
            inner.stroke()
            ctx.restoreGState()
        }
    }

    private func drawJarvisCursor(ctx: CGContext, primary: NSColor, secondary: NSColor) {
        // Luminous comet trail behind Jarvis's virtual pointer.
        if cursorTrail.count >= 2 {
            for idx in 1..<cursorTrail.count {
                let frac = CGFloat(idx) / CGFloat(cursorTrail.count)
                let seg = NSBezierPath()
                seg.move(to: cursorTrail[idx - 1])
                seg.line(to: cursorTrail[idx])
                primary.withAlphaComponent(frac * 0.45).setStroke()
                seg.lineWidth = 1.5 + frac * 3.5
                seg.lineCapStyle = .round
                seg.stroke()
            }
        }

        // Virtual Liquid Glass pointer tip anchored exactly at cursorPosition.
        let scale: CGFloat = 1.0 - 0.14 * clickPressPulse
        let p = cursorPosition
        let arrow = NSBezierPath()
        arrow.move(to: p)
        arrow.line(to: NSPoint(x: p.x, y: p.y - 21.0 * scale))
        arrow.line(to: NSPoint(x: p.x + 5.8 * scale, y: p.y - 16.0 * scale))
        arrow.line(to: NSPoint(x: p.x + 10.2 * scale, y: p.y - 23.0 * scale))
        arrow.line(to: NSPoint(x: p.x + 13.4 * scale, y: p.y - 21.2 * scale))
        arrow.line(to: NSPoint(x: p.x + 9.2 * scale, y: p.y - 14.3 * scale))
        arrow.line(to: NSPoint(x: p.x + 16.2 * scale, y: p.y - 14.0 * scale))
        arrow.close()

        ctx.saveGState()
        ctx.setShadow(offset: .zero, blur: 10, color: primary.withAlphaComponent(0.85).cgColor)
        if let grad = NSGradient(colors: [
            NSColor.white.withAlphaComponent(0.95),
            primary.withAlphaComponent(0.85),
            secondary.withAlphaComponent(0.80),
        ]) {
            grad.draw(in: arrow, angle: -45)
        } else {
            primary.setFill()
            arrow.fill()
        }
        NSColor.white.withAlphaComponent(0.95).setStroke()
        arrow.lineWidth = 1.35
        arrow.stroke()
        ctx.restoreGState()

        // Frosted "Jarvis" micro-badge floating next to the virtual pointer.
        let badgeStr = cursorBadgeText as NSString
        let badgeAttrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 10, weight: .semibold),
            .foregroundColor: NSColor.white.withAlphaComponent(0.96),
        ]
        let textSize = badgeStr.size(withAttributes: badgeAttrs)
        let pillRect = NSRect(
            x: p.x + 15.0,
            y: p.y - 28.0,
            width: textSize.width + 12.0,
            height: 17.0
        )
        let pill = NSBezierPath(roundedRect: pillRect, xRadius: 8.5, yRadius: 8.5)
        NSColor(calibratedRed: 0.06, green: 0.10, blue: 0.18, alpha: 0.72).setFill()
        pill.fill()
        primary.withAlphaComponent(0.80).setStroke()
        pill.lineWidth = 1.0
        pill.stroke()
        badgeStr.draw(
            at: NSPoint(x: pillRect.minX + 6.0, y: pillRect.minY + (pillRect.height - textSize.height) / 2.0),
            withAttributes: badgeAttrs
        )
    }
}

@MainActor
private final class ArmedPillView: NSView {
    var statusText: String = "Jarvis × Hachi · Liquid Glass (Esc×2 to take over)"

    override func draw(_ dirtyRect: NSRect) {
        let pill = NSBezierPath(roundedRect: bounds.insetBy(dx: 1, dy: 1), xRadius: 15, yRadius: 15)
        if let grad = NSGradient(colors: [
            NSColor(calibratedRed: 0.12, green: 0.18, blue: 0.28, alpha: 0.78),
            NSColor(calibratedRed: 0.05, green: 0.09, blue: 0.15, alpha: 0.84),
        ]) {
            grad.draw(in: pill, angle: -90)
        }

        // Top glass specular rim.
        NSColor.white.withAlphaComponent(0.38).setStroke()
        pill.lineWidth = 1.1
        pill.stroke()

        let dotRect = NSRect(x: 12, y: (bounds.height - 8) / 2, width: 8, height: 8)
        NSColor(calibratedRed: 0.22, green: 0.86, blue: 0.96, alpha: 1.0).setFill()
        NSBezierPath(ovalIn: dotRect).fill()

        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 11.5, weight: .semibold),
            .foregroundColor: NSColor.white.withAlphaComponent(0.96),
        ]
        NSAttributedString(string: statusText, attributes: attrs).draw(
            at: NSPoint(x: 26, y: (bounds.height - 14.5) / 2)
        )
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

/// Non-activating transparent Liquid Glass HUD combining the full-screen perimeter frame,
/// virtual Jarvis cursor with comet trail and click ripples, frosted top pill, and the
/// Aurora Orb + macOS Menu Bar NSStatusItem without stealing focus.
@MainActor
final class VisionOverlayHUD {
    private var glassPanel: NSPanel?
    private var glassView: LiquidGlassCanvasView?
    private var pillPanel: NSPanel?
    private var orbPanel: NSPanel?
    private var orbView: AuroraOrbView?
    private var statusItem: NSStatusItem?
    private var menuTarget: StatusBarMenuTarget?
    private var enabled = false
    private var orbVisible = false
    private(set) var currentState: HachiOrbState = .idle
    var onUserResumeRequested: (() -> Void)?
    var onUserStopRequested: (() -> Void)?

    var isLiquidGlassActive: Bool {
        glassPanel != nil && glassView != nil
    }

    var isVirtualCursorVisible: Bool {
        glassView?.cursorVisible ?? false
    }

    func enable(
        label: String = "Jarvis × Hachi · Active (Esc×2 to take over)",
        showAuroraOrb: Bool = false
    ) {
        if !enabled {
            let app = NSApplication.shared
            if app.activationPolicy() == .prohibited {
                app.setActivationPolicy(.accessory)
            }
            enabled = true
        }
        guard let screen = NSScreen.main ?? NSScreen.screens.first else { return }

        // Full-display click-through Liquid Glass perimeter + Virtual Jarvis Cursor canvas.
        let fullFrame = screen.frame
        if let existingGlass = glassPanel {
            existingGlass.setFrame(fullFrame, display: true)
        } else {
            let gp = makeNonActivatingPanel(rect: fullFrame, clickThrough: true)
            let gv = LiquidGlassCanvasView(frame: NSRect(origin: .zero, size: fullFrame.size))
            gv.orbState = currentState
            gp.contentView = gv
            glassPanel = gp
            glassView = gv
        }
        glassView?.startAnimating()
        glassPanel?.orderFrontRegardless()

        let width: CGFloat = 324
        let height: CGFloat = 30
        let rect = NSRect(
            x: screen.frame.midX - width / 2,
            y: screen.visibleFrame.maxY - height - 10,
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
        glassView?.orbState = state
        if let caption {
            orbView?.caption = caption
        }
        if let micLevel {
            orbView?.updateMicLevel(micLevel)
        }
        statusItem?.button?.toolTip = "Jarvis × Hachi · \(state.label)"
    }

    func updateMicLevel(_ level: Double) {
        orbView?.updateMicLevel(level)
    }

    private func desktopPointToCanvasPoint(_ cgPoint: CGPoint) -> NSPoint? {
        guard let panel = glassPanel else { return nil }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        let screenPoint = NSPoint(x: cgPoint.x, y: primaryHeight - cgPoint.y)
        return NSPoint(
            x: screenPoint.x - panel.frame.origin.x,
            y: screenPoint.y - panel.frame.origin.y
        )
    }

    func moveJarvisCursor(toDesktopPoint cgPoint: CGPoint, badge: String? = nil) {
        guard enabled, let local = desktopPointToCanvasPoint(cgPoint) else { return }
        glassView?.moveCursor(to: local, badge: badge)
    }

    func flashClickReticle(atDesktopPoint cgPoint: CGPoint) {
        guard enabled else { return }
        if orbView != nil || glassView != nil {
            setState(.acting)
        }
        guard let local = desktopPointToCanvasPoint(cgPoint) else { return }
        glassView?.triggerClickRipple(at: local)
    }

    func flashInspectRegion(desktopRect: WindowRect) {
        guard enabled, let panel = glassPanel else { return }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        let appKitY = primaryHeight - (desktopRect.y + desktopRect.height)
        let localRect = NSRect(
            x: desktopRect.x - panel.frame.origin.x,
            y: appKitY - panel.frame.origin.y,
            width: desktopRect.width,
            height: desktopRect.height
        )
        glassView?.triggerInspectBox(localRect)
    }

    func disable() {
        glassView?.stopAnimating()
        glassPanel?.orderOut(nil)
        glassPanel = nil
        glassView = nil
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
