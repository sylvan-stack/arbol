import AppKit
import SwiftUI

/// Keeps the rows visible up to the usable height of the window's display.
struct FlagWindowSizing: NSViewRepresentable {
    let preferredSize: NSSize

    func makeNSView(context: Context) -> SizingView { SizingView() }

    func updateNSView(_ view: SizingView, context: Context) {
        guard view.preferredSize != preferredSize else { return }
        view.preferredSize = preferredSize
        view.scheduleFit(fitHeight: true)
    }

    final class SizingView: NSView {
        var preferredSize: NSSize = .zero
        private var fitScheduled = false
        private var fitHeight = false

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            NotificationCenter.default.removeObserver(self)
            guard let window else { return }
            for name in [NSWindow.didChangeScreenNotification, NSWindow.didEndLiveResizeNotification,
                         NSWindow.didExitFullScreenNotification] {
                NotificationCenter.default.addObserver(
                    self, selector: #selector(fitChanged(_:)), name: name, object: window
                )
            }
            NotificationCenter.default.addObserver(
                self, selector: #selector(fitChanged(_:)), name: NSApplication.didChangeScreenParametersNotification,
                object: nil
            )
            scheduleFit(fitHeight: true)
        }

        @objc private func fitChanged(_ notification: Notification) { scheduleFit() }

        func scheduleFit(fitHeight: Bool = false) {
            self.fitHeight = self.fitHeight || fitHeight
            guard !fitScheduled else { return }
            fitScheduled = true
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.fitScheduled = false
                self.fitWindow()
            }
        }

        private func fitWindow() {
            guard let window, let screen = window.screen ?? NSScreen.main,
                  !window.styleMask.contains(.fullScreen), !window.inLiveResize else { return }

            let available = screen.visibleFrame
            let frame = window.frame
            let desired = window.frameRect(forContentRect: NSRect(origin: .zero, size: preferredSize)).size
            let minimum = NSSize(width: min(ceil(desired.width), available.width),
                                 height: min(ceil(desired.height), available.height))
            let size = NSSize(width: min(max(frame.width, minimum.width), available.width),
                              height: fitHeight ? minimum.height : min(max(frame.height, minimum.height), available.height))
            fitHeight = false
            if window.minSize != minimum { window.minSize = minimum }
            guard frame.size != size else { return }

            let x = min(max(frame.minX, available.minX), available.maxX - size.width)
            let y = min(max(frame.maxY - size.height, available.minY), available.maxY - size.height)
            window.setFrame(NSRect(origin: NSPoint(x: x, y: y), size: size), display: true)
        }
    }
}
