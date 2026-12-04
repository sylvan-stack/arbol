import AppKit
import SwiftUI

private let usage = "Usage: arbol-flags [--profile FILE] | --version | --help"
private let version = "1.0.0"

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

    init() {
        let args = CommandLine.arguments
        let env = ProcessInfo.processInfo.environment
        let home = env["ARBOL_HOME"].map { URL(fileURLWithPath: $0, isDirectory: true) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".arbol")
        let path = args.count == 3 ? URL(fileURLWithPath: (args[2] as NSString).expandingTildeInPath)
            : home.appendingPathComponent("appconfig/Arbol:Local:Features.json")
        _editor = StateObject(wrappedValue: Editor(Profile(url: path.standardizedFileURL)))
    }

    var body: some Scene {
        Window("Arbol Flags", id: "flags") { FlagWindow(editor: editor) }
            .defaultSize(width: 650, height: 440)
    }
}
