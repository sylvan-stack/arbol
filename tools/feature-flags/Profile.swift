import Foundation
import CoreFoundation
import Darwin

struct ProfileError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

struct Flag: Identifiable {
    let id: String
    let enabled: Bool

    static func valid(_ key: String) -> Bool {
        key.range(of: #"\A[a-z][a-zA-Z0-9_-]{0,63}\z"#, options: .regularExpression) != nil
    }
}

struct Profile {
    typealias Values = [String: [String: Any]]
    let url: URL

    struct Snapshot {
        let bytes: Data?
        let values: Values

        var flags: [Flag] {
            values.map { Flag(id: $0.key, enabled: $0.value["enabled"] as! Bool) }
                .sorted { $0.id < $1.id }
        }
    }

    func read() throws -> Snapshot {
        let bytes: Data
        do {
            bytes = try Data(contentsOf: url)
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return Snapshot(bytes: nil, values: [:])
        }
        guard let values = try JSONSerialization.jsonObject(with: bytes) as? Values else {
            throw ProfileError("Expected a JSON object containing flag keys and their values.")
        }
        for (key, value) in values {
            guard Flag.valid(key), let enabled = value["enabled"] as? NSNumber,
                  CFGetTypeID(enabled) == CFBooleanGetTypeID() else {
                throw ProfileError("Invalid flag ‘\(key)’. Each flag needs a valid key and a boolean enabled value.")
            }
        }
        return Snapshot(bytes: bytes, values: values)
    }

    func update(_ previous: Snapshot, change: (inout Values) throws -> Void) throws -> Snapshot {
        let directory = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                               attributes: [.posixPermissions: 0o700])
        let fd = open(directory.path, O_RDONLY | O_DIRECTORY | O_CLOEXEC)
        guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        defer { close(fd) }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            throw ProfileError("The profile is busy. Reload and try again.")
        }
        let current = try read()
        guard current.bytes == previous.bytes else {
            throw ProfileError("The profile changed on disk. Reload to review the latest flags.")
        }
        var values = current.values
        try change(&values)
        var bytes = try JSONSerialization.data(withJSONObject: values, options: [.prettyPrinted, .sortedKeys])
        bytes.append(0x0a)
        try bytes.write(to: url, options: .atomic)
        return Snapshot(bytes: bytes, values: values)
    }
}
