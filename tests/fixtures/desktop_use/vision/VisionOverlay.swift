import AppKit
import CoreGraphics
import Foundation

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

/// Non-activating, click-through transparent HUD showing armed state and click reticles
/// without stealing focus from the target app.
@MainActor
final class VisionOverlayHUD {
    private var pillPanel: NSPanel?
    private var reticlePanel: NSPanel?
    private var hideReticleWorkItem: DispatchWorkItem?
    private var enabled = false

    func enable(label: String = "Hachi Vision · Armed (Esc×2 to stop)") {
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
            panel = makeClickThroughPanel(rect: rect)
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
    }

    func flashClickReticle(atDesktopPoint cgPoint: CGPoint) {
        guard enabled else { return }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        let size: CGFloat = 38
        // Convert top-left Quartz desktop point to AppKit bottom-left screen coordinates.
        let appKitY = primaryHeight - cgPoint.y
        let rect = NSRect(
            x: cgPoint.x - size / 2,
            y: appKitY - size / 2,
            width: size,
            height: size
        )
        let panel: NSPanel
        if let existing = reticlePanel {
            panel = existing
            panel.setFrame(rect, display: true)
        } else {
            panel = makeClickThroughPanel(rect: rect)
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
        enabled = false
    }

    private func makeClickThroughPanel(rect: NSRect) -> NSPanel {
        let panel = NSPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        return panel
    }
}
