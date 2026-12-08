import AppKit
import SwiftUI

private let usage = "Usage: arbol-flags [--profile FILE] | --version | --help"
private let version = "1.0.1"

@main
enum Command {
    @MainActor static func main() {
        let args = Array(CommandLine.arguments.dropFirst())
        switch args {
        case ["--version"]: print("arbol-flags \(version)")
        case ["--help"], ["-h"]: print(usage)
        default:
            if !(args.isEmpty || (args.count == 2 && args[0] == "--profile" && !args[1].isEmpty)) {
                FileHandle.standardError.write(Data((usage + "\n").utf8))
                exit(64)
            }
            FlagsApp.main()
        }
    }
}

private final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

private struct FlagsApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var editor: Editor
    private let isTemporary: Bool

    init() {
        let args = CommandLine.arguments
        let env = ProcessInfo.processInfo.environment
        let home = env["ARBOL_HOME"].map { URL(fileURLWithPath: $0, isDirectory: true) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".arbol")
        let path = args.count == 3 ? URL(fileURLWithPath: (args[2] as NSString).expandingTildeInPath)
            : home.appendingPathComponent("appconfig/Arbol:Local:Features.json")
        let installed = home.appendingPathComponent("apps/Arbol Flags.app", isDirectory: true)
        isTemporary = Bundle.main.bundleURL.standardizedFileURL.resolvingSymlinksInPath().path
            != installed.standardizedFileURL.resolvingSymlinksInPath().path
        _editor = StateObject(wrappedValue: Editor(Profile(url: path.standardizedFileURL)))
    }

    var body: some Scene {
        Window("Arbol Flags", id: "flags-compact") { FlagWindow(editor: editor, isTemporary: isTemporary) }
            .windowStyle(.hiddenTitleBar)
            .defaultSize(width: FlagWindow.preferredWidth, height: 440)
            .commands {
                CommandGroup(replacing: .newItem) {
                    Button("New Flag…") { editor.adding = true }
                        .keyboardShortcut("n")
                        .disabled(editor.snapshot == nil)
                    Button("Reload Profile") { editor.reload() }
                        .keyboardShortcut("r")
                }
            }
    }
}
