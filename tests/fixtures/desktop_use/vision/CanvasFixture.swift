import AppKit
import Foundation

struct CanvasRectState: Codable, Equatable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

struct CanvasFixtureState: Codable, Equatable {
    let armPresses: Int
    let decoyPresses: Int
    let generation: Int
    let moved: Bool
    let ambiguous: Bool
    let occluded: Bool
    let windowId: UInt32
    let backingScale: Double
    let contentOriginYFromTop: Double
    let armRect: CanvasRectState
    let decoyRect: CanvasRectState
}

enum FixtureControlCommand: String {
    case reset = "org.opengigantic.hachi.vision.reset"
    case moveTarget = "org.opengigantic.hachi.vision.move_target"
    case setAmbiguous = "org.opengigantic.hachi.vision.set_ambiguous"
    case setOccluded = "org.opengigantic.hachi.vision.set_occluded"
    case clearOccluded = "org.opengigantic.hachi.vision.clear_occluded"
}

@MainActor
final class VisualOnlyCanvasView: NSView {
    override var isFlipped: Bool { true }

    var armRect = NSRect(x: 56, y: 96, width: 150, height: 60)
    var duplicateArmRect: NSRect?
    var decoyRect = NSRect(x: 274, y: 96, width: 150, height: 60)
    var armPresses = 0
    var decoyPresses = 0
    var onStateChange: (() -> Void)?

    // Intentionally expose zero actionable Accessibility elements on the canvas.
    override func isAccessibilityElement() -> Bool { false }
    override func accessibilityChildren() -> [Any]? { [] }
    override func accessibilityHitTest(_ point: NSPoint) -> Any? { nil }

    override func draw(_ dirtyRect: NSRect) {
        NSColor(calibratedRed: 0.96, green: 0.97, blue: 0.98, alpha: 1.0).setFill()
        bounds.fill()

        drawText(
            "Hachi Vision Canvas",
            in: NSRect(x: 24, y: 20, width: bounds.width - 48, height: 28),
            color: NSColor(calibratedRed: 0.12, green: 0.15, blue: 0.20, alpha: 1.0),
            size: 18,
            weight: .semibold,
            alignment: .left
        )

        drawButton(
            rect: armRect,
            label: "ARM",
            fill: NSColor(calibratedRed: 0.08, green: 0.42, blue: 0.92, alpha: 1.0),
            textColor: .white
        )

        if let duplicate = duplicateArmRect {
            drawButton(
                rect: duplicate,
                label: "ARM",
                fill: NSColor(calibratedRed: 0.08, green: 0.42, blue: 0.92, alpha: 1.0),
                textColor: .white
            )
        }

        drawButton(
            rect: decoyRect,
            label: "IDLE",
            fill: NSColor(calibratedRed: 0.80, green: 0.83, blue: 0.88, alpha: 1.0),
            textColor: NSColor(calibratedRed: 0.18, green: 0.22, blue: 0.28, alpha: 1.0)
        )

        let badgeColor = armPresses > 0
            ? NSColor(calibratedRed: 0.06, green: 0.56, blue: 0.30, alpha: 1.0)
            : NSColor(calibratedRed: 0.35, green: 0.39, blue: 0.46, alpha: 1.0)
        let statusRect = NSRect(x: 24, y: bounds.height - 52, width: bounds.width - 48, height: 32)
        let statusPath = NSBezierPath(roundedRect: statusRect, xRadius: 8, yRadius: 8)
        badgeColor.setFill()
        statusPath.fill()

        drawText(
            "ARM count: \(armPresses)   IDLE count: \(decoyPresses)",
            in: NSRect(x: 36, y: bounds.height - 46, width: bounds.width - 72, height: 22),
            color: .white,
            size: 14,
            weight: .medium,
            alignment: .center
        )
    }

    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        if armRect.contains(point) || (duplicateArmRect?.contains(point) ?? false) {
            armPresses += 1
            needsDisplay = true
            onStateChange?()
        } else if decoyRect.contains(point) {
            decoyPresses += 1
            needsDisplay = true
            onStateChange?()
        }
    }

    private func drawButton(rect: NSRect, label: String, fill: NSColor, textColor: NSColor) {
        let path = NSBezierPath(roundedRect: rect, xRadius: 12, yRadius: 12)
        fill.setFill()
        path.fill()

        NSColor(calibratedWhite: 0.0, alpha: 0.15).setStroke()
        path.lineWidth = 1.5
        path.stroke()

        drawText(
            label,
            in: NSRect(x: rect.minX, y: rect.midY - 12, width: rect.width, height: 24),
            color: textColor,
            size: 18,
            weight: .bold,
            alignment: .center
        )
    }

    private func drawText(
        _ string: String,
        in rect: NSRect,
        color: NSColor,
        size: CGFloat,
        weight: NSFont.Weight,
        alignment: NSTextAlignment
    ) {
        let style = NSMutableParagraphStyle()
        style.alignment = alignment
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: size, weight: weight),
            .foregroundColor: color,
            .paragraphStyle: style,
        ]
        NSAttributedString(string: string, attributes: attrs).draw(in: rect)
    }
}

@MainActor
final class VisionFixtureDelegate: NSObject, NSApplicationDelegate {
    private let stateURL: URL
    private let sessionID: String
    private let window: NSWindow
    private let canvas: VisualOnlyCanvasView
    private var occluderWindow: NSWindow?
    private var generation = 0
    private var moved = false
    private var ambiguous = false
    private var occluded = false

    init(stateURL: URL, sessionID: String) {
        self.stateURL = stateURL
        self.sessionID = sessionID
        let contentRect = NSRect(x: 0, y: 0, width: 480, height: 320)
        self.window = NSWindow(
            contentRect: contentRect,
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        self.canvas = VisualOnlyCanvasView(frame: contentRect)
        super.init()
        window.title = "Hachi Vision Fixture"
        window.contentView = canvas
        canvas.onStateChange = { [weak self] in
            self?.writeState()
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApplication.shared.setActivationPolicy(.regular)
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate()
        registerControlObservers()
        writeState()
    }

    private func registerControlObservers() {
        let center = DistributedNotificationCenter.default()
        for cmd in [
            FixtureControlCommand.reset,
            .moveTarget,
            .setAmbiguous,
            .setOccluded,
            .clearOccluded,
        ] {
            center.addObserver(
                self,
                selector: #selector(handleControlNotification(_:)),
                name: Notification.Name(cmd.rawValue),
                object: sessionID,
                suspensionBehavior: .deliverImmediately
            )
        }
    }

    @objc private func handleControlNotification(_ note: Notification) {
        guard let cmd = FixtureControlCommand(rawValue: note.name.rawValue) else { return }
        switch cmd {
        case .reset:
            canvas.armRect = NSRect(x: 56, y: 96, width: 150, height: 60)
            canvas.duplicateArmRect = nil
            canvas.armPresses = 0
            canvas.decoyPresses = 0
            moved = false
            ambiguous = false
            setOccluderVisible(false)
        case .moveTarget:
            // Move target inside the canvas without changing window frame or focus.
            canvas.armRect = NSRect(x: 274, y: 186, width: 150, height: 60)
            moved = true
        case .setAmbiguous:
            canvas.duplicateArmRect = NSRect(x: 56, y: 186, width: 150, height: 60)
            ambiguous = true
        case .setOccluded:
            setOccluderVisible(true)
        case .clearOccluded:
            setOccluderVisible(false)
        }
        generation += 1
        canvas.needsDisplay = true
        canvas.displayIfNeeded()
        writeState()
    }

    private func setOccluderVisible(_ visible: Bool) {
        occluded = visible
        if !visible {
            occluderWindow?.orderOut(nil)
            return
        }
        // Position an opaque floating panel directly over the ARM button without taking key focus.
        let contentFrame = window.contentRect(forFrameRect: window.frame)
        let arm = canvas.armRect
        // Convert flipped canvas rect to AppKit bottom-left screen coordinates.
        let screenRect = NSRect(
            x: contentFrame.minX + arm.minX - 12,
            y: contentFrame.maxY - arm.maxY - 12,
            width: arm.width + 24,
            height: arm.height + 24
        )
        let panel: NSPanel
        if let existing = occluderWindow as? NSPanel {
            panel = existing
            panel.setFrame(screenRect, display: true)
        } else {
            panel = NSPanel(
                contentRect: screenRect,
                styleMask: [.borderless, .nonactivatingPanel],
                backing: .buffered,
                defer: false
            )
            panel.level = .floating
            panel.backgroundColor = NSColor(calibratedRed: 0.90, green: 0.25, blue: 0.20, alpha: 1.0)
            panel.isOpaque = true
            panel.hidesOnDeactivate = false
            occluderWindow = panel
        }
        panel.orderFront(nil)
    }

    private func writeState() {
        let contentFrame = window.contentRect(forFrameRect: window.frame)
        let titleBarHeight = Double(window.frame.maxY - contentFrame.maxY)
        let state = CanvasFixtureState(
            armPresses: canvas.armPresses,
            decoyPresses: canvas.decoyPresses,
            generation: generation,
            moved: moved,
            ambiguous: ambiguous,
            occluded: occluded,
            windowId: UInt32(window.windowNumber),
            backingScale: Double(window.backingScaleFactor),
            contentOriginYFromTop: titleBarHeight,
            armRect: CanvasRectState(
                x: Double(canvas.armRect.origin.x),
                y: Double(canvas.armRect.origin.y),
                width: Double(canvas.armRect.size.width),
                height: Double(canvas.armRect.size.height)
            ),
            decoyRect: CanvasRectState(
                x: Double(canvas.decoyRect.origin.x),
                y: Double(canvas.decoyRect.origin.y),
                width: Double(canvas.decoyRect.size.width),
                height: Double(canvas.decoyRect.size.height)
            )
        )
        guard let data = try? JSONEncoder().encode(state) else { return }
        let tempURL = stateURL.appendingPathExtension("tmp")
        try? data.write(to: tempURL, options: .atomic)
        _ = try? FileManager.default.replaceItemAt(stateURL, withItemAt: tempURL)
    }
}
