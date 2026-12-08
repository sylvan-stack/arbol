import Foundation

enum DeckTalkRelay {
    static let label = "local.deck-talk.forester-feed"

    struct Status: Sendable {
        let disabled: Bool
        let loaded: Bool
        let running: Bool

        var detail: String {
            if loaded && disabled { return "Disabled in macOS, with the relay still loaded." }
            if running { return "The relay is running." }
            if loaded { return "Enabled in macOS. Waiting for the relay process." }
            if disabled { return "Paused in macOS." }
            return "The relay is currently unloaded."
        }
    }

    private struct Failure: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private static let domain = "gui/\(getuid())"
    private static let service = "\(domain)/\(label)"

    private static func agentPath() throws -> String {
        let url = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/\(label).plist")
        guard let data = try? Data(contentsOf: url),
              let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              plist["Label"] as? String == label else {
            throw Failure("The Deck Talk relay is unavailable. Its LaunchAgent is missing or invalid.")
        }
        return url.path
    }

    static func status() throws -> Status {
        _ = try agentPath()
        let overrides = try launchctl(["print-disabled", domain])
        try check(overrides, operation: "read the relay setting")
        let disabled = overrides.output.split(separator: "\n").contains { line in
            let parts = line.components(separatedBy: "=>")
            guard parts.count == 2, parts[0].trimmingCharacters(in: .whitespaces) == "\"\(label)\"" else {
                return false
            }
            return ["disabled", "true"].contains(parts[1].trimmingCharacters(in: .whitespaces))
        }
        let job = try launchctl(["print", service])
        if job.code != 0 && !job.output.contains("Could not find service") {
            try check(job, operation: "read the relay status")
        }
        let running = job.code == 0 && job.output.split(separator: "\n").contains {
            $0.trimmingCharacters(in: .whitespaces) == "state = running"
        }
        return Status(disabled: disabled, loaded: job.code == 0, running: running)
    }

    static func setEnabled(_ enabled: Bool) throws -> Status {
        let path = try agentPath()
        let previous = try status()
        if enabled {
            try check(launchctl(["enable", service]), operation: "enable the relay")
            do {
                if !previous.loaded {
                    let result = try launchctl(["bootstrap", domain, path])
                    if result.code != 0, try !status().loaded {
                        try check(result, operation: "start the relay")
                    }
                }
            } catch {
                if previous.disabled {
                    try check(launchctl(["disable", service]), operation: "restore the paused relay setting")
                }
                throw error
            }
        } else {
            try check(launchctl(["disable", service]), operation: "disable the relay")
            if try status().loaded {
                let result = try launchctl(["bootout", service])
                if result.code != 0, try status().loaded {
                    try check(result, operation: "stop the relay")
                }
            }
        }
        let current = try status()
        guard current.loaded == enabled, current.disabled == !enabled else {
            throw Failure("macOS did not apply the requested relay state.")
        }
        return current
    }

    private typealias Result = (code: Int32, output: String)

    private static func launchctl(_ args: [String]) throws -> Result {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        process.arguments = args
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        try process.run()
        let output = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(decoding: output, as: UTF8.self))
    }

    private static func check(_ result: Result, operation: String) throws {
        guard result.code == 0 else {
            throw Failure("Could not \(operation). \(result.output.trimmingCharacters(in: .whitespacesAndNewlines))")
        }
    }
}
