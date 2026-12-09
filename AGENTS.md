# Arbol repository instructions

## Arbol design-system synchronization

The shared design reference is the private repository
https://github.com/sylvan-stack/arbol-design-system.

Every user-requested UI/UX design change must also update that repository as
part of the same task. Do not change only this application's design and leave
the shared reference stale. This includes styling, tokens, components, layouts,
navigation, responsive behavior, forms, dialogs, states and accessibility.
Backend-only changes with no observable UI/UX effect are exempt.

Before implementing a design change, locate the design-system checkout or use
`gh repo clone sylvan-stack/arbol-design-system`, then read its root AGENTS.md
and relevant design contracts. Follow its synchronization workflow: reuse or
generalize shared components, update executable stories and affected sections
and pages, document the resulting contract, and validate both implementations.
Keep production integrations in this application and fictional fixtures in the
design system. Preserve unrelated work in both repositories.

When delivering, identify the changes and validation in both repositories and
link their commits or PRs when available. Follow repository delivery rules and
the user's publishing instructions. If access or another dependency blocks
the shared update, explicitly report the unfinished work; do not claim the
design task is complete or remotely synchronized. Explicit user instructions
limiting scope or requesting a temporary experiment take precedence; disclose
any resulting divergence.

## Test execution policy

Run the checks needed to verify the requested implementation or release in the same task.
Choose focused cases from [TESTS.md](TESTS.md) and [MID_TIER.md](MID_TIER.md).
An Exchange writer release uses the installed payloads, writer interlock and recovery
procedure. The agent can perform the release and verify the resulting Exchanges directly.

Keep runnable suites small. A new function, branch or option does not need a
matching test automatically. Each retained case must add distinct consequential
information. Routine permutations, copied defaults, mocked success/forwarding
and redundant CRUD are low tier; use the strategy's examples and admission bar.
Before adding a test read the nearby retained cases and
low-tier comments so the rejected idea is not recreated.

Keep existing rejected cases as literal comments at the end of their test files,
marked `LOW TIER — DO NOT ENABLE OR RECREATE`, with original ID, reason, retained
evidence when applicable and source revision. An entirely low-tier file is
comment-only. Record low/commented status and footer location in the inventory.
Never use skipped tests, disabled suites or executable wrappers as archives.
Re-admission requires distinct new evidence.

Report the checks actually run.

## Builds

Two kinds of Build exist. Use these words and no others.

- A **Candidate** is a Build made for testing. A Candidate app shows an orange outline.
- The **Installed Build**, also called the Installation, is the Build in use. Say "installed" or "current".

"Build this candidate" means run `scripts/build` and run the result for testing. Leave the Installed Build as
it is unless the owner says "build and install it". "Install this candidate" means run
`scripts/install <candidate-folder>`, which makes the Candidate the Installed Build. The words "promote" and
"stable Build" are retired.

`scripts/build` prints the Candidate folder in `~/Builds/arbol-candidates/<component>/<build>/`.
`scripts/install` moves it to `~/.arbol/installed/<component>/<build>/` and links the component's commands in
`~/.arbol/bin/`. A Build runs static checks and no tests.
