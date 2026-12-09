import AppKit
import SwiftUI

private struct RestrictionGroup: Identifiable {
    struct Rule: Identifiable {
        let id: String
        let label: String
        let detail: String
        let fallback: Bool
    }

    let id: String
    let label: String
    let rules: [Rule]

    var modeKey: String { id + "__group_override" }
    static let temporaryOutline = Rule(id: "arbol_builds__temporary_outline", label: "Show temporary Build outline",
                                       detail: "Outlines preview and candidate windows in orange.",
                                       fallback: true)
    static let builds = Self(id: "arbol_builds", label: "Builds", rules: [
        temporaryOutline,
        .init(id: "arbol_builds__limit_promotion_tests", label: "Keep stable promotion test-free by default",
              detail: "Sets the default for arbol-builds promote. Off selects the candidate’s unit tests.",
              fallback: true),
        .init(id: "arbol_builds__require_stable_install_paths", label: "Require stable installation locations",
              detail: "Requires physical destinations in arbol-builds release and promote. Off allows supported aliases within the same managed area.",
              fallback: true)
    ])

    static let all = [builds]
    static let keys = Set(all.flatMap { group in [group.id, group.modeKey] + group.rules.map(\.id) })

    /// Forester is retired. Saved values of its switches stay in the profile and out of the window.
    static func isRetired(_ key: String) -> Bool { key.hasPrefix("agent_policy__") }
}

private enum GroupMode: String, CaseIterable {
    case off = "Off"
    case individual = "Individual"
    case on = "On"

    init(_ forcedValue: Bool?) {
        switch forcedValue {
        case true?: self = .on
        case false?: self = .off
        case nil: self = .individual
        }
    }

    var forcedValue: Bool? {
        switch self {
        case .off: false
        case .individual: nil
        case .on: true
        }
    }
}

@MainActor
final class Editor: ObservableObject {
    private let profile: Profile
    @Published private(set) var snapshot: Profile.Snapshot?
    @Published var error: String?
    @Published var draft = ""
    @Published var adding = false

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
        if RestrictionGroup.keys.contains(draft) { return "This key is managed in its restriction group." }
        if RestrictionGroup.isRetired(draft) { return "Keys that start with agent_policy__ belong to retired switches." }
        if snapshot?.values[draft] != nil { return "This key already exists." }
        return nil
    }

    private func edit(_ change: (inout Profile.Values) -> Void) -> Bool {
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
        if edit({ $0[draft] = ["enabled": false] }) {
            draft = ""
            adding = false
        }
    }

    func set(_ flag: Flag, enabled: Bool) {
        _ = edit { $0[flag.id]?["enabled"] = enabled }
    }

    /// Saves one value for several flags in a single profile update. Group overrides keep their mode.
    func set(keys: [String], enabled: Bool) {
        _ = edit { values in
            for key in keys {
                values[key, default: [:]]["enabled"] = enabled
            }
        }
    }

    func remove(_ flag: Flag) {
        _ = edit { $0.removeValue(forKey: flag.id) }
    }

    private func enabled(_ rule: RestrictionGroup.Rule, values: Profile.Values) -> Bool {
        values[rule.id]?["enabled"] as? Bool ?? rule.fallback
    }

    var temporaryOutlineEnabled: Bool {
        let values = snapshot?.values ?? [:]
        return (values[RestrictionGroup.builds.modeKey]?["enabled"] as? Bool)
            ?? enabled(RestrictionGroup.temporaryOutline, values: values)
    }

    fileprivate func mode(for group: RestrictionGroup) -> Binding<GroupMode> {
        Binding {
            GroupMode(self.snapshot?.values[group.modeKey]?["enabled"] as? Bool)
        } set: { mode in
            _ = self.edit { values in
                if let enabled = mode.forcedValue {
                    values[group.modeKey, default: [:]]["enabled"] = enabled
                } else {
                    values.removeValue(forKey: group.modeKey)
                }
            }
        }
    }

    fileprivate func setting(_ rule: RestrictionGroup.Rule) -> Binding<Bool> {
        Binding {
            self.enabled(rule, values: self.snapshot?.values ?? [:])
        } set: { enabled in
            _ = self.edit { values in
                values[rule.id, default: [:]]["enabled"] = enabled
            }
        }
    }
}

struct FlagWindow: View {
    static let preferredWidth: CGFloat = 520
    private static let titleHeight: CGFloat = 40
    private static let selectionBarHeight: CGFloat = 49

    @ObservedObject var editor: Editor
    let isTemporary: Bool
    @State private var removing: Flag?
    @State private var hoveredFlag: String?
    @State private var rowsHeight: CGFloat = 0
    @State private var selecting = false
    @State private var selected: Set<String> = []

    var body: some View {
        VStack(spacing: 0) {
            Text("Arbol Flags")
                .font(.system(size: 14, weight: .semibold))
                .frame(maxWidth: .infinity, minHeight: Self.titleHeight)
                .allowsHitTesting(false)
                .background(WindowDragArea())

            ScrollView {
                VStack(alignment: .leading, spacing: 5) {
                    if editor.snapshot != nil {
                        ForEach(RestrictionGroup.all) { group in
                            groupRows(group)
                        }
                    }
                    ForEach(additionalFlags) { flag in
                        additionalFlagRow(flag)
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 8)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { rowsHeight = $0 }
            }
            .scrollBounceBehavior(.basedOnSize)

            if selecting {
                selectionBar
            }
        }
        .frame(minWidth: 350, minHeight: 145)
        .background(FlagWindowSizing(preferredSize: NSSize(
            width: Self.preferredWidth,
            height: max(180, Self.titleHeight + rowsHeight + (selecting ? Self.selectionBarHeight : 0))
        )))
        .overlay {
            if isTemporary && editor.temporaryOutlineEnabled {
                Rectangle().strokeBorder(Color(nsColor: .systemOrange), lineWidth: 3)
                    .ignoresSafeArea(.container, edges: .top)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
        }
        .overlayPreferenceValue(HoveredFlagBounds.self) { anchor in
            if let anchor, let key = hoveredFlag {
                GeometryReader { geometry in
                    let row = geometry[anchor]
                    if row.maxY > Self.titleHeight && row.minY < geometry.size.height {
                        flagKey(key, above: row, in: geometry.size)
                    }
                }
                .allowsHitTesting(false)
                .accessibilityHidden(true)
            }
        }
        .ignoresSafeArea(.container, edges: .top)
        .sheet(isPresented: $editor.adding) {
            VStack(alignment: .leading, spacing: 12) {
                Text("New flag").font(.headline)
                TextField("Flag key", text: $editor.draft)
                if let problem = editor.validation ?? editor.error {
                    Text(problem).foregroundStyle(.secondary)
                }
                HStack {
                    Spacer()
                    Button("Cancel", role: .cancel) { editor.adding = false }
                    Button("Add") { editor.add() }
                        .keyboardShortcut(.defaultAction)
                        .disabled(editor.draft.isEmpty || editor.validation != nil)
                }
            }
            .padding(20)
            .frame(width: 350)
        }
        .alert("Arbol Flags", isPresented: Binding(
            get: { editor.error != nil && !editor.adding },
            set: { if !$0 { editor.error = nil } }
        )) {
            Button("OK", role: .cancel) {}
        } message: { Text(editor.error ?? "") }
        .alert("Remove flag?", isPresented: Binding(get: { removing != nil },
            set: { if !$0 { removing = nil } }), presenting: removing) { flag in
                Button("Cancel", role: .cancel) {}
                Button("Remove", role: .destructive) { editor.remove(flag) }
            } message: { flag in Text("Remove ‘\(flag.id)’ and its attributes from this profile?") }
    }

    private var additionalFlags: [Flag] {
        editor.snapshot?.flags.filter {
            !RestrictionGroup.keys.contains($0.id) && !RestrictionGroup.isRetired($0.id)
        } ?? []
    }

    /// Selected flag codes in display order. Codes that left the profile are skipped.
    private var selectedKeys: [String] {
        guard editor.snapshot != nil else { return [] }
        let displayed = RestrictionGroup.all.flatMap { $0.rules.map(\.id) } + additionalFlags.map(\.id)
        return displayed.filter(selected.contains)
    }

    private func selection(of key: String) -> Binding<Bool> {
        Binding {
            selected.contains(key)
        } set: { isSelected in
            if isSelected {
                selected.insert(key)
            } else {
                selected.remove(key)
            }
        }
    }

    /// Turns selection mode on, then selects the flag, or clears it when it is already selected.
    private func toggleSelection(_ key: String) {
        selecting = true
        if selected.contains(key) {
            selected.remove(key)
        } else {
            selected.insert(key)
        }
    }

    private var selectionBar: some View {
        VStack(spacing: 0) {
            Divider()
            HStack {
                Button("Cancel") {
                    selecting = false
                    selected = []
                }
                .keyboardShortcut(.cancelAction)
                Spacer()
                Group {
                    Button("Copy Codes") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(selectedKeys.joined(separator: ","), forType: .string)
                    }
                    .help("Copies the selected flag codes, separated by commas.")
                    Button("Disable Selected") { editor.set(keys: selectedKeys, enabled: false) }
                    Button("Enable Selected") { editor.set(keys: selectedKeys, enabled: true) }
                }
                .disabled(selectedKeys.isEmpty)
            }
            .padding(.horizontal, 20)
            .frame(maxHeight: .infinity)
        }
        .frame(height: Self.selectionBarHeight)
    }

    private func groupRows(_ group: RestrictionGroup) -> some View {
        let selection = editor.mode(for: group)
        let dimmed = selection.wrappedValue == .off
        return VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(group.label).fontWeight(.semibold).accessibilityHidden(true)
                Spacer()
                Picker(group.label, selection: selection) {
                    ForEach(GroupMode.allCases, id: \.self) { mode in
                        Text(mode.rawValue).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize(horizontal: true, vertical: false)
            }
            .frame(minHeight: 34)

            ForEach(group.rules) { rule in
                flagRow(rule.label, key: rule.id, isOn: editor.setting(rule), detail: rule.detail)
                    .saturation(dimmed ? 0 : 1)
                    .opacity(dimmed ? 0.55 : 1)
                    .padding(.leading, 17)
            }
        }
    }

    private func additionalFlagRow(_ flag: Flag) -> some View {
        let setting = Binding(
            get: { editor.snapshot?.values[flag.id]?["enabled"] as? Bool ?? false },
            set: { editor.set(flag, enabled: $0) }
        )
        return flagRow(flag.id, key: flag.id, isOn: setting)
            .contextMenu { Button("Remove…") { removing = flag } }
    }

    private func flagRow(_ title: String, key: String, isOn: Binding<Bool>, detail: String? = nil) -> some View {
        HStack(spacing: 8) {
            if selecting {
                Toggle(isOn: selection(of: key)) { Text(title) }
                    .toggleStyle(.checkbox)
                    .labelsHidden()
            }
            Toggle(isOn: isOn) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(title)
                    if let detail {
                        Text(detail).font(.caption).foregroundStyle(.secondary).accessibilityHidden(true)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                .padding(.vertical, detail == nil ? 0 : 5)
            }
                .toggleStyle(FlagToggleStyle(commandClick: { toggleSelection(key) }))
                .frame(minHeight: 34)
                .contentShape(Rectangle())
                .onHover { inside in
                    if inside { hoveredFlag = key }
                    else if hoveredFlag == key { hoveredFlag = nil }
                }
                .anchorPreference(key: HoveredFlagBounds.self, value: .bounds) {
                    hoveredFlag == key ? $0 : nil
                }
                .accessibilityLabel(title)
                .accessibilityHint([detail, key].compactMap { $0 }.joined(separator: " "))
                .accessibilityActions {
                    Button(selected.contains(key) ? "Deselect" : "Select") { toggleSelection(key) }
                }
        }
    }

    private func flagKey(_ key: String, above row: CGRect, in size: CGSize) -> some View {
        let surface = Color(nsColor: .textColor)
        // A partly scrolled row starts at the bottom of the fixed header.
        let visibleTop = max(Self.titleHeight, row.minY)
        return VStack(alignment: .leading, spacing: 0) {
            Text(verbatim: key)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(Color(nsColor: .textBackgroundColor))
                .padding(.horizontal, 9)
                .padding(.vertical, 4)
                .background(surface, in: RoundedRectangle(cornerRadius: 6))
            Path { tip in
                tip.move(to: .zero)
                tip.addLine(to: CGPoint(x: 10, y: 0))
                tip.addLine(to: CGPoint(x: 5, y: 5))
                tip.closeSubpath()
            }
            .fill(surface)
            .frame(width: 10, height: 5)
            .padding(.leading, 12)
        }
        .fixedSize(horizontal: false, vertical: true)
        .compositingGroup()
        .shadow(color: .black.opacity(0.25), radius: 3, y: 1)
        .frame(width: max(0, size.width - row.minX - 12), height: visibleTop - 3, alignment: .bottomLeading)
        .offset(x: row.minX)
    }
}

private struct HoveredFlagBounds: PreferenceKey {
    static let defaultValue: Anchor<CGRect>? = nil

    static func reduce(value: inout Anchor<CGRect>?, nextValue: () -> Anchor<CGRect>?) {
        value = nextValue() ?? value
    }
}

private struct FlagToggleStyle: ToggleStyle {
    /// Runs instead of the switch toggle when the row is clicked with Command held.
    let commandClick: () -> Void

    func makeBody(configuration: Configuration) -> some View {
        Button {
            if NSEvent.modifierFlags.contains(.command) {
                commandClick()
            } else {
                configuration.isOn.toggle()
            }
        } label: {
            FlagSwitchRow(isOn: configuration.isOn, label: configuration.label)
        }
        .buttonStyle(.plain)
        .accessibilityRepresentation {
            Toggle(isOn: configuration.$isOn) { configuration.label }.toggleStyle(.switch)
        }
    }
}

private struct FlagSwitchRow<Label: View>: View {
    let isOn: Bool
    let label: Label

    var body: some View {
        HStack {
            label
            Spacer()
            Capsule()
                .fill(isOn ? Color.green : Color.secondary.opacity(0.25))
                .frame(width: 38, height: 22)
                .overlay(alignment: isOn ? .trailing : .leading) {
                    Circle().fill(.white).frame(width: 16, height: 16).padding(3)
                }
        }
        .contentShape(Rectangle())
    }
}

private struct WindowDragArea: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView { DragView() }
    func updateNSView(_ view: NSView, context: Context) {}

    private final class DragView: NSView {
        override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
    }
}
