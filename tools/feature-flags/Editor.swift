import SwiftUI
import AppKit

@MainActor
final class Editor: ObservableObject {
    let profile: Profile
    @Published private(set) var snapshot: Profile.Snapshot?
    @Published var error: String?
    @Published var draft = ""

    init(_ profile: Profile) {
        self.profile = profile
        reload()
    }

    func reload() {
        do {
            snapshot = try profile.read()
            error = nil
        } catch {
            snapshot = nil
            self.error = error.localizedDescription
        }
    }

    var validation: String? {
        guard !draft.isEmpty else { return nil }
        if !Flag.valid(draft) {
            return "Start with a lowercase letter. Use up to 64 letters, digits, hyphens or underscores."
        }
        if snapshot?.values[draft] != nil { return "This key already exists." }
        return nil
    }

    private func edit(_ change: (inout Profile.Values) throws -> Void) -> Bool {
        guard let snapshot else { return false }
        do {
            self.snapshot = try profile.update(snapshot, change: change)
            error = nil
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    func add() {
        guard !draft.isEmpty, validation == nil else { return }
        if edit({ $0[draft] = ["enabled": false] }) { draft = "" }
    }

    func set(_ flag: Flag, enabled: Bool) {
        _ = edit { $0[flag.id]?["enabled"] = enabled }
    }

    func remove(_ flag: Flag) {
        _ = edit { $0.removeValue(forKey: flag.id) }
    }
}

struct FlagWindow: View {
    @ObservedObject var editor: Editor
    @State private var removing: Flag?

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Feature flags").font(.largeTitle.bold())
                    Text(editor.profile.url.path).font(.caption.monospaced())
                        .foregroundStyle(.secondary).textSelection(.enabled)
                }
                Spacer()
                Button { editor.reload() } label: { Label("Reload", systemImage: "arrow.clockwise") }
                    .keyboardShortcut("r")
            }
            if let error = editor.error {
                Label(error, systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.primary).textSelection(.enabled)
            }
            if let snapshot = editor.snapshot {
                if snapshot.values.isEmpty {
                    ContentUnavailableView("No flags yet", systemImage: "flag",
                                           description: Text("Add a key below to create your first flag."))
                } else {
                    List(snapshot.flags) { flag in
                        HStack(spacing: 18) {
                            Toggle(isOn: Binding(get: { flag.enabled }, set: { editor.set(flag, enabled: $0) })) {
                                Text(flag.id).font(.body.monospaced()).textSelection(.enabled)
                            }.toggleStyle(.switch)
                            Button { removing = flag } label: { Image(systemName: "trash") }
                                .buttonStyle(.borderless)
                                .accessibilityLabel("Remove \(flag.id)").help("Remove flag")
                        }.padding(.vertical, 4)
                    }.listStyle(.bordered)
                }
                Spacer(minLength: 0)
                Divider()
                HStack {
                    TextField("New flag key", text: $editor.draft).onSubmit { editor.add() }
                    Button("Add flag") { editor.add() }
                        .disabled(editor.draft.isEmpty || editor.validation != nil)
                }
                Text(editor.validation ?? "New flags start off. Changes save to the profile immediately.")
                    .font(.caption).foregroundStyle(.secondary)
            } else { Spacer() }
        }
        .padding(22).frame(minWidth: 520, minHeight: 320)
        .alert("Remove flag?", isPresented: Binding(get: { removing != nil },
            set: { if !$0 { removing = nil } }), presenting: removing) { flag in
                Button("Cancel", role: .cancel) {}
                Button("Remove", role: .destructive) { editor.remove(flag) }
            } message: { flag in Text("Remove ‘\(flag.id)’ and its attributes from this profile?") }
    }
}
