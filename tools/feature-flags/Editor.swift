import AppKit
import SwiftUI

private struct RestrictionGroup: Identifiable {
    enum Hook: String {
        case all = "All Forester hooks"
        case preToolUse = "PreToolUse"
        case postToolUse = "PostToolUse"
        case userPromptSubmit = "UserPromptSubmit"
        case stop = "Stop"
        case sessionEnd = "SessionEnd"
        case preCommit = "pre-commit"
        case prePush = "pre-push"
        case commitMsg = "commit-msg"
    }

    struct Rule: Identifiable {
        let id: String
        let label: String
        let detail: String
        let fallback: () -> Bool
        var previousGroupKeys: [String] = []
        var hooks: [Hook] = []
        /// The row offers Check beside Off and On: no instruction, and Forester checks the action.
        var offersCheck = false
    }

    let id: String
    let label: String
    let rules: [Rule]

    var modeKey: String { id + "__group_override" }
    static let temporaryOutline = Rule(id: "arbol_builds__temporary_outline", label: "Show temporary Build outline",
                                       detail: "Outlines preview and candidate windows in orange.",
                                       fallback: { true })
    static let builds = Self(id: "arbol_builds", label: "Builds", rules: [
        temporaryOutline,
        .init(id: "arbol_builds__limit_promotion_tests", label: "Keep stable promotion test-free by default",
              detail: "Sets the default for arbol-builds promote. Off selects the candidate’s unit tests.",
              fallback: { true }),
        .init(id: "arbol_builds__require_stable_install_paths", label: "Require stable installation locations",
              detail: "Requires physical destinations in arbol-builds release and promote. Off allows supported aliases within the same managed area.",
              fallback: { true })
    ])

    private static let oldCueCards = "agent_policy__cue_cards"
    private static let oldNativeLaunches = "agent_policy__native_launches"
    private static let oldEditing = "agent_policy__editing"
    // Bookings and edit checks are deprecated (FOR-D149). Saved values of their switches stay out of the list of other flags.
    private static let retired = [
        oldEditing + "__require_intention",
        "agent_policy__forester__require_edit_booking",
        "agent_policy__forester__report_unbooked_shell_edits",
        "agent_policy__forester__report_shell_edits_outside_intention",
        "agent_policy__forester__send_shell_edit_reports",
        "agent_policy__forester__interrupt_kimi_shell_reports",
        "agent_policy__forester__require_booking_for_checkpoint_apply",
    ]
    static let forester = Self(id: "agent_policy__forester", label: "Forester", rules: [
        .init(id: "agent_policy__forester__run", label: "Run Forester",
              detail: "Runs automatic checks and prepares Cue Cards. Session and prompt tracking continue when paused.",
              fallback: { true }, hooks: [.preToolUse, .postToolUse, .userPromptSubmit, .stop]),
        .init(id: "agent_policy__forester__feed", label: "Publish Forester Feed",
              detail: "Publishes new Feed posts. Ledger recording and existing posts stay available when paused.",
              fallback: { true }, hooks: [.all]),
        .init(id: oldNativeLaunches + "__require_app_request", label: "Require request to launch Arbol apps",
              detail: "Requires an owner request before launching Elma, Seqoya, or Willo.",
              fallback: { true }, previousGroupKeys: [oldNativeLaunches + "__group_override"], hooks: [.preToolUse]),
        .init(id: oldNativeLaunches + "__require_browser_test_request", label: "Require request to run Browser native tests",
              detail: "Requires an owner request before running a Browser native test or smoke check.",
              fallback: { true }, previousGroupKeys: [oldNativeLaunches + "__group_override"], hooks: [.preToolUse]),
        .init(id: oldCueCards + "__delivery", label: "Deliver Cue Cards",
              detail: "Adds matching Cue Cards when a prompt is submitted.", fallback: deliveryDefault,
              previousGroupKeys: [oldCueCards + "__group_override"], hooks: [.userPromptSubmit]),
        .init(id: oldCueCards + "__stop_on_unread", label: "Require reading before finishing",
              detail: "Pauses turn completion once when required Cue Card material is unread.", fallback: unreadStopDefault,
              previousGroupKeys: [oldCueCards + "__group_override", oldCueCards], hooks: [.stop]),
        .init(id: "agent_policy__forester__wait_for_kimi_read_receipts", label: "Wait for Kimi read receipts",
              detail: "Waits up to half a second for late read receipts when Kimi checks for unread Cue Cards.",
              fallback: { true }, hooks: [.stop]),
        .init(id: "agent_policy__forester__require_cue_reading", label: "Require stale and overflow Cue Card reading",
              detail: "Makes current source ranges and overflow files required reading. Off delivers them as optional references.",
              fallback: { true }, hooks: [.userPromptSubmit, .stop]),
        .init(id: "agent_policy__forester__require_unfinished_leaf_step", label: "Require an unfinished leaf step",
              detail: "Checks the named plan step in forester intend and forester commit. Off accepts completed steps and steps with children.",
              fallback: { true }),
        .init(id: "agent_policy__forester__require_managed_commits", label: "Require Forester for managed commits",
              detail: "Refuses direct git commit in Mycel-enabled code checkouts. Off lets Git commit there directly.",
              fallback: { true }, hooks: [.preToolUse, .preCommit]),
        .init(id: "agent_policy__forester__require_managed_pushes", label: "Require Forester for managed pushes",
              detail: "Refuses direct git push from Mycel-enabled code checkouts. Off lets Git push from there directly.",
              fallback: { true }, hooks: [.preToolUse, .prePush]),
        .init(id: "agent_policy__forester__keep_shared_checkouts_on_main", label: "Keep shared checkouts on main",
              detail: "Refuses creating or renaming branches in Sylvan Stack shared checkouts and corpora.",
              fallback: { true }, hooks: [.preToolUse]),
        .init(id: "agent_policy__forester__restrict_worktree_locations", label: "Restrict worktree locations",
              detail: "Limits new worktrees to .claude/worktrees or a folder outside every checkout and corpus.",
              fallback: { true }, hooks: [.preToolUse]),
        .init(id: "agent_policy__forester__disallow_corpus_worktrees", label: "Disallow corpus worktrees",
              detail: "Refuses git worktree add in a corpus.",
              fallback: { true }, hooks: [.preToolUse]),
        .init(id: "agent_policy__forester__protect_shared_branches", label: "Protect shared branches from linked worktrees",
              detail: "Keeps linked worktrees from committing on, pushing to, or renaming main and the shared checkout branch.",
              fallback: { true }, hooks: [.preToolUse, .preCommit, .prePush]),
        .init(id: "agent_policy__forester__require_linked_tree_hooks", label: "Require Git hooks in linked worktrees",
              detail: "Refuses --no-verify and a different hooks path in linked worktrees.",
              fallback: { true }, hooks: [.preToolUse, .preCommit, .prePush]),
        .init(id: "agent_policy__forester__restrict_linked_pushes_to_origin", label: "Restrict linked worktree pushes to origin",
              detail: "Limits pushes from linked worktrees to origin at its configured address.",
              fallback: { true }, hooks: [.preToolUse, .prePush]),
        .init(id: "agent_policy__forester__require_clean_finished_release", label: "Require a clean territory for a finished release",
              detail: "Refuses forester release --reason finished while the territory has uncommitted files. Off releases the booking and leaves those files in the checkout.",
              fallback: { true }),
        .init(id: "agent_policy__forester__checkpoint_stopped_releases", label: "Checkpoint and restore files on a stopped release",
              detail: "Saves the uncommitted files of a booking released as stopped or by its session ending, then restores the checkout. Off leaves the files in place.",
              fallback: { true }, hooks: [.sessionEnd]),
        .init(id: "agent_policy__forester__require_registered_publication_route", label: "Require the registered checkout and default branch to publish",
              detail: "Refuses a new forester commit plan made with other Mycel settings or on a branch that publishes elsewhere than the default branch. Off accepts both.",
              fallback: { true }),
        .init(id: "agent_policy__forester__require_beat_step_for_managed_code", label: "Require a Beat step for Mycel-enabled code",
              detail: "Requires a Beat booking and a named plan step for an Intention on Mycel-enabled code. Off also accepts an Intention without a step.",
              fallback: { true }),
        .init(id: "agent_policy__forester__require_matching_requirement_origin", label: "Require a matching requirement Origin",
              detail: "Requires an Origin that resolves to a requirement named by the plan step. Off accepts a Step Intention without one.",
              fallback: { true }),
        .init(id: "agent_policy__forester__require_active_saga_arc", label: "Require an active Saga and Arc",
              detail: "Checks Saga and Arc start conditions in forester beat take and forester beat next.", fallback: { true }, hooks: [.userPromptSubmit]),
        .init(id: "agent_policy__forester__enforce_beat_prerequisites", label: "Respect Beat order and prerequisites",
              detail: "Requires finished prerequisites when forester beat take or forester beat next selects a Beat.", fallback: { true }, hooks: [.userPromptSubmit]),
        .init(id: "agent_policy__forester__prevent_duplicate_beat_work", label: "Prevent duplicate work on a Beat",
              detail: "Checks shared ownership in forester beat take and forester beat next. The owning chat can resume.", fallback: { true }, hooks: [.userPromptSubmit]),
        .init(id: "agent_policy__forester__reserve_saga_closure", label: "Reserve Saga closure for the owner",
              detail: "Makes forester refresh-status stop at Ready to Close once the Saga’s Arcs are Done.", fallback: { true }, hooks: [.userPromptSubmit]),
        .init(id: "agent_policy__forester__continue_unfinished_work", label: "Continue unfinished work in opted-in chats",
              detail: "Requests continuation after a qualifying unfinished reply in an opted-in chat. Applies at native Stop and after Pi settles.", fallback: { true }, hooks: [.stop]),
        .init(id: "agent_policy__forester__clarify_unresolved_blocker", label: "Clarify an unresolved blocker",
              detail: "Asks about an unclear blocker in an opted-in chat. Applies at native Stop and after Pi settles.", fallback: { true }, hooks: [.stop]),
        .init(id: "agent_policy__forester__show_build_output_reminder", label: "Show build output reminder",
              detail: "Reminds the agent once per session where to put temporary builds and when they are cleaned up.",
              fallback: { true }, hooks: [.preToolUse]),
        .init(id: "agent_policy__forester__confine_build_outputs", label: "Confine temporary output to the allocated workspace",
              detail: "Limits writes within the temporary Build root to the allocated run in forester builds run.",
              fallback: { true }),
        .init(id: "agent_policy__forester__protect_installed_builds", label: "Protect installed registries during temporary Builds",
              detail: "Blocks writes to the installed Arbol and Mycel Build registries in forester builds run.",
              fallback: { true })
    ])

    private static let systemInstructionsKey = "agent_policy__system_instructions"
    static let systemInstructions = Self(id: systemInstructionsKey, label: "System Instructions", rules: [
        .init(id: systemInstructionsKey + "__require_validation_summary", label: "Require a validation summary",
              detail: "Asks Steady agents to report checks and results after changing code.",
              fallback: { false }),
        .init(id: systemInstructionsKey + "__state_assumptions", label: "Require consequential assumptions to be stated",
              detail: "Asks Steady agents to state consequential assumptions in their final response.",
              fallback: { false }),
        .init(id: systemInstructionsKey + "__require_dependency_approval", label: "Require approval for new dependencies",
              detail: "Requires owner approval before Steady agents add a runtime dependency.",
              fallback: { false }),
        .init(id: systemInstructionsKey + "__limit_edit_scope", label: "Limit edits to the requested scope",
              detail: "Keeps unrelated cleanup, refactoring, and formatting out of the change.", fallback: { false }),
        .init(id: systemInstructionsKey + "__require_fix_evidence", label: "Require evidence before declaring a fix",
              detail: "Asks for evidence from the affected entry point before calling a bug fixed.", fallback: { false }),
        .init(id: systemInstructionsKey + "__cite_sources_for_findings", label: "Cite sources for findings",
              detail: "Asks for file and line references or document sections in research and reviews.", fallback: { false }),
        .init(id: systemInstructionsKey + "__require_migration_rollback", label: "Require a rollback plan for migrations",
              detail: "Asks Steady agents to explain recovery before applying a schema or data migration.",
              fallback: { false }),
        .init(id: systemInstructionsKey + "__require_specified_behavior", label: "Require specified behavior",
              detail: "Pauses planning when the requested behavior has no specification. Applies at Steady Intake, in Forester Cue Cards, and in forester instructions.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__check_owner_goal_conflicts", label: "Pause on an Owner Goal conflict",
              detail: "Asks the owner to resolve a conflict with an active Owner Goal. Applies at Steady Intake, in Forester Cue Cards, and in forester instructions.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__limit_delivery_scope", label: "Limit delivery to agreed work",
              detail: "Keeps delivery Beats within the agreed implementation and Build. Applies at Steady Intake, in Forester Cue Cards, and in forester instructions.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__separate_extra_work", label: "Keep extra work out of delivery dependencies",
              detail: "Keeps extra testing, review, and qualification outside the delivery order. Applies at Steady Intake, in Forester Cue Cards, and in forester instructions.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_delegation_request", label: "Require authorization to delegate",
              detail: "Adds the delegation authorization instruction at Steady Intake and in Forester-managed native prompts.", fallback: { true }),
        .init(id: systemInstructionsKey + "__require_reported_test_bug", label: "Require an owner-reported bug for retained tests",
              detail: "Requires a specific bug the owner found and reported before keeping a regression test.", fallback: { true }),
        .init(id: systemInstructionsKey + "__limit_unit_diagnostics", label: "Limit diagnostics to focused temporary unit tests",
              detail: "Keeps unit diagnostics focused on the implementation issue and discards temporary source.", fallback: { true }),
        .init(id: systemInstructionsKey + "__exclude_integration_and_mocks", label: "Exclude integration tests and mocks",
              detail: "Keeps integration tests and mocks outside implementation Beats.", fallback: { true }),
        .init(id: systemInstructionsKey + "__require_verification_scope", label: "Require scope for behavioral verification",
              detail: "At Steady Intake, asks for explicit scope before behavioral verification outside the promotion unit selection.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_mid_tier_scope", label: "Require scope for mid-tier tests",
              detail: "At Steady Intake, requires an explicit mid-tier request even when other verification is in scope.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_rerun_approval", label: "Require fresh approval for applicable reruns",
              detail: "At Steady Intake, requires fresh approval for reruns when the component requires per-run consent.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_applicable_runbooks", label: "Require applicable skills and runbooks",
              detail: "Requires consulting the applicable skill or runbook at Steady Intake and in Forester guidance.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_prescribed_tool", label: "Require the prescribed tool",
              detail: "Applies the local tool-choice rule, including the Cloudflare CLI and Wrangler exception.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_workflow_opt_in", label: "Require explicit workflow activation",
              detail: "Requires an explicit request for opt-in workflows such as Nex Colab and session-wide learn mode.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_corpus_placement", label: "Require corpus placement and authoring rules",
              detail: "Places authored documents in the resolved corpus and follows its authoring conventions.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__exclude_runtime_output", label: "Keep runtime output outside the corpus",
              detail: "Keeps temporary output, packages, caches, and raw runtime evidence outside authored corpus files.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_valid_source_refs", label: "Require valid Source Refs",
              detail: "Requires supported Source Refs that resolve to the sources of authored claims.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_ingest_approval", label: "Require ingest authorization",
              detail: "Requires the owner’s approval for the repository and scope of a Mycel ingest.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_embedding_approval", label: "Require embedding authorization",
              detail: "Requires the owner’s approval for the Mycel embedding pass separately from ingest.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__require_pin_evidence", label: "Require evidence for provenance pin changes",
              detail: "Requires conformance evidence before changing provenance pins or confirming claims.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__split_long_jobs", label: "Split long jobs where supported",
              detail: "Asks agents to split work that may run past five minutes into the smallest practical steps.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__record_long_job_owner", label: "Record long jobs with their owner",
              detail: "Asks agents to record long jobs with their Beat ID or the Outside Sagas prefix, including indivisible jobs.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__limit_jobs_to_one_repo", label: "Limit Mycel jobs to one repository",
              detail: "Scopes each Mycel ingest or embedding invocation to one repository, regardless of duration.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__sync_design_system", label: "Synchronize Arbol UI changes",
              detail: "Asks agents to update the Arbol design-system reference with observable UI changes.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__check_publication_privacy", label: "Check privacy before publication",
              detail: "Asks agents to check material for credentials and private data before an authorized publication.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__redact_production_logs", label: "Redact production log reports",
              detail: "Asks agents to redact guest and personal details from production log evidence in reports.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__queue_pr_findings", label: "Queue PR findings for human posting",
              detail: "Keeps pull request findings in the review queue for the human reviewer to post.",
              fallback: { true }),
        .init(id: systemInstructionsKey + "__pause_at_application_review", label: "Stop at application review",
              detail: "Stops job applications at the final review screen for the owner.",
              fallback: { true })
    ])

    private static let gitIdentityKey = "agent_policy__git_identity"
    static let gitIdentity = Self(id: gitIdentityKey, label: "Git identity", rules: [
        .init(id: gitIdentityKey + "__require_owner_identity", label: "Require the configured Git identity",
              detail: "On tells agents to use the configured author and committer identity. Check refuses a commit that carries another one.",
              fallback: { true }, hooks: [.preToolUse, .commitMsg], offersCheck: true),
        .init(id: gitIdentityKey + "__disallow_commit_attribution", label: "Exclude agent credit from commits",
              detail: "On tells agents to omit agent credit from commit messages and trailers. Check refuses a commit message that has it.",
              fallback: { true }, hooks: [.preToolUse, .commitMsg], offersCheck: true),
        .init(id: gitIdentityKey + "__disallow_pr_attribution", label: "Exclude agent credit from pull requests",
              detail: "On tells agents to omit agent credit from pull request titles and descriptions. Check refuses a pull request that has it.",
              fallback: { true }, hooks: [.preToolUse], offersCheck: true),
        .init(id: gitIdentityKey + "__require_history_rewrite_request", label: "Require a request for identity rewrites",
              detail: "On tells agents to get the owner’s request before rewriting identity or attribution history. Check refuses the first rewrite of a chat.",
              fallback: { true }, hooks: [.preToolUse], offersCheck: true)
    ])

    static let all = [forester, systemInstructions, gitIdentity, builds]
    static let keys: Set<String> = {
        let current = all.flatMap { group in [group.id, group.modeKey] + group.rules.map(\.id) }
        let previous = [oldCueCards, oldNativeLaunches, oldEditing].flatMap { key in
            [key, key + "__group_override", key + "__last_position"]
        }
        return Set(current + previous + retired)
    }()

    private static var cueSettingsFolder: URL {
        let root = ProcessInfo.processInfo.environment["FORESTER_ROOT"].flatMap { path in
            path.isEmpty ? nil : URL(fileURLWithPath: path, isDirectory: true)
        } ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Artifacts/forester")
        return root.appendingPathComponent("cues", isDirectory: true)
    }

    private static func unreadStopDefault() -> Bool {
        struct Setting: Decodable { let enabled: Bool }
        let file = cueSettingsFolder.appendingPathComponent("unread-stop.json")
        do {
            return try JSONDecoder().decode(Setting.self, from: Data(contentsOf: file)).enabled
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return true
        } catch {
            return false
        }
    }

    private static func deliveryDefault() -> Bool {
        struct Setting: Decodable { let mode: String }
        let file = cueSettingsFolder.appendingPathComponent("mode.json")
        do {
            return try JSONDecoder().decode(Setting.self, from: Data(contentsOf: file)).mode == "on"
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return true
        } catch {
            return false
        }
    }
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

/// How a rule that offers Check reaches the agent.
private enum Delivery: String, CaseIterable {
    case off = "Off"
    case check = "Check"
    case on = "On"

    /// The profile attribute that marks Check on an enabled flag.
    static let attribute = "delivery"
    static let onViolation = "on_violation"
}

@MainActor
final class Editor: ObservableObject {
    private let profile: Profile
    @Published private(set) var snapshot: Profile.Snapshot?
    @Published private(set) var relayStatus: DeckTalkRelay.Status?
    @Published private(set) var relayBusy = false
    @Published private(set) var relayError: String?
    @Published var error: String?
    @Published var draft = ""
    @Published var adding = false
    private var defaults: [String: Bool] = [:]

    init(_ profile: Profile) {
        self.profile = profile
        reload()
    }

    func reload() {
        defaults = Dictionary(uniqueKeysWithValues: RestrictionGroup.all.flatMap { group in
            group.rules.map { ($0.id, $0.fallback()) }
        })
        do {
            snapshot = try profile.read()
            error = nil
        } catch {
            snapshot = nil
            self.error = error.localizedDescription
        }
        refreshRelay()
    }

    var relayEditable: Bool { relayStatus != nil && !relayBusy }

    var relayDetail: String {
        let purpose = "Forwards Forester Feed posts to the Stream Deck."
        let status = relayStatus?.detail
            ?? (relayBusy ? "Checking macOS relay status…" : "Relay status unavailable.")
        return [purpose, status, relayError].compactMap { $0 }.joined(separator: " ")
    }

    var relaySetting: Binding<Bool> {
        Binding {
            self.relayStatus?.loaded ?? false
        } set: { enabled in
            guard self.relayEditable else { return }
            self.refreshRelay(setting: enabled)
        }
    }

    func refreshRelay(setting: Bool? = nil) {
        guard !relayBusy else { return }
        relayBusy = true
        relayError = nil
        Task {
            defer { relayBusy = false }
            do {
                relayStatus = try await Task.detached {
                    if let setting { return try DeckTalkRelay.setEnabled(setting) }
                    return try DeckTalkRelay.status()
                }.value
            } catch {
                relayError = error.localizedDescription
                if setting != nil {
                    relayStatus = await Task.detached { try? DeckTalkRelay.status() }.value
                } else {
                    relayStatus = nil
                }
            }
        }
    }

    var validation: String? {
        guard !draft.isEmpty else { return nil }
        if !Flag.valid(draft) {
            return "Start with a lowercase letter. Use up to 64 letters, digits, hyphens or underscores."
        }
        if RestrictionGroup.keys.contains(draft) { return "This key is managed in its restriction group." }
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
        for key in [rule.id] + rule.previousGroupKeys {
            if let value = values[key]?["enabled"] as? Bool { return value }
        }
        return defaults[rule.id, default: false]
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

    /// Off saves the flag disabled and keeps its attribute. Check and On save it enabled with and without the attribute.
    fileprivate func delivery(_ rule: RestrictionGroup.Rule) -> Binding<Delivery> {
        Binding {
            let values = self.snapshot?.values ?? [:]
            guard self.enabled(rule, values: values) else { return .off }
            return values[rule.id]?[Delivery.attribute] as? String == Delivery.onViolation ? .check : .on
        } set: { delivery in
            _ = self.edit { values in
                values[rule.id, default: [:]]["enabled"] = delivery != .off
                switch delivery {
                case .off: break
                case .check: values[rule.id]?[Delivery.attribute] = Delivery.onViolation
                case .on: values[rule.id]?.removeValue(forKey: Delivery.attribute)
                }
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
                    relayRows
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
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            editor.refreshRelay()
        }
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
        editor.snapshot?.flags.filter { !RestrictionGroup.keys.contains($0.id) } ?? []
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
                Group {
                    if rule.offersCheck {
                        deliveryRow(rule)
                    } else {
                        flagRow(rule.label, key: rule.id, isOn: editor.setting(rule), detail: rule.detail,
                                hooks: rule.hooks)
                    }
                }
                .saturation(dimmed ? 0 : 1)
                .opacity(dimmed ? 0.55 : 1)
                .padding(.leading, 17)
            }
        }
    }

    private var relayRows: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text("Deck Talk").fontWeight(.semibold)
                .frame(minHeight: 34)
                .accessibilityAddTraits(.isHeader)
            flagRow("Relay Forester Feed", key: DeckTalkRelay.label, isOn: editor.relaySetting,
                    detail: editor.relayDetail, selectable: false)
                .disabled(!editor.relayEditable)
                .padding(.leading, 17)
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

    private func flagLabel(_ title: String, detail: String?, hookNames: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
            if let detail {
                Text(detail).font(.caption).foregroundStyle(.secondary).accessibilityHidden(true)
            }
            if !hookNames.isEmpty {
                Text(hookNames).font(.system(.caption2, design: .monospaced)).foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .padding(.vertical, detail == nil ? 0 : 5)
    }

    /// Reports the hovered row, so the window shows its code key above it.
    private func hoverTracked(_ row: some View, key: String) -> some View {
        row.frame(minHeight: 34)
            .contentShape(Rectangle())
            .onHover { inside in
                if inside { hoveredFlag = key }
                else if hoveredFlag == key { hoveredFlag = nil }
            }
            .anchorPreference(key: HoveredFlagBounds.self, value: .bounds) {
                hoveredFlag == key ? $0 : nil
            }
    }

    /// A rule with three states. Command-click on its text selects the row, as on a switch row.
    private func deliveryRow(_ rule: RestrictionGroup.Rule) -> some View {
        let hookNames = rule.hooks.map(\.rawValue).joined(separator: " · ")
        return HStack(spacing: 8) {
            if selecting {
                Toggle(isOn: selection(of: rule.id)) { Text(rule.label) }
                    .toggleStyle(.checkbox)
                    .labelsHidden()
            }
            hoverTracked(HStack {
                flagLabel(rule.label, detail: rule.detail, hookNames: hookNames)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                    .onTapGesture {
                        if NSEvent.modifierFlags.contains(.command) { toggleSelection(rule.id) }
                    }
                Picker(rule.label, selection: editor.delivery(rule)) {
                    ForEach(Delivery.allCases, id: \.self) { delivery in
                        Text(delivery.rawValue).tag(delivery)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .fixedSize(horizontal: true, vertical: false)
                .accessibilityHint([rule.detail, "Forester hooks in Check: \(hookNames).", rule.id]
                    .joined(separator: " "))
                .accessibilityActions {
                    Button(selected.contains(rule.id) ? "Deselect" : "Select") { toggleSelection(rule.id) }
                }
            }, key: rule.id)
        }
    }

    private func flagRow(_ title: String, key: String, isOn: Binding<Bool>, detail: String? = nil,
                         hooks: [RestrictionGroup.Hook] = [], selectable: Bool = true) -> some View {
        let hookNames = hooks.map(\.rawValue).joined(separator: " · ")
        return HStack(spacing: 8) {
            if selecting && selectable {
                Toggle(isOn: selection(of: key)) { Text(title) }
                    .toggleStyle(.checkbox)
                    .labelsHidden()
            }
            hoverTracked(
                Toggle(isOn: isOn) { flagLabel(title, detail: detail, hookNames: hookNames) }
                    .toggleStyle(FlagToggleStyle(commandClick: selectable ? { toggleSelection(key) } : nil)),
                key: key
            )
                .accessibilityLabel(title)
                .accessibilityHint([detail, hooks.isEmpty ? nil : "Forester hooks: \(hookNames).", key]
                    .compactMap { $0 }.joined(separator: " "))
                .accessibilityActions {
                    if selectable {
                        Button(selected.contains(key) ? "Deselect" : "Select") { toggleSelection(key) }
                    }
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
    let commandClick: (() -> Void)?

    func makeBody(configuration: Configuration) -> some View {
        Button {
            if let commandClick, NSEvent.modifierFlags.contains(.command) {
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
