"""Live restart inventory. A selection, receipt, lease path or stopped PID alone is not an instance."""

import json
import re
import subprocess
import time
from pathlib import Path

from arbol_installation.paths import browser_support, build_registry

from .config import NATIVE_APPLICATIONS, bundle_info, native_bundles
from .promotion import stable_lock, verify_native
from .service import browser_release_number

# csops returns the hash of the code actually mapped into this process, not that of the
# (possibly replaced) executable at its path. Keep the NSRunningApplication object through quit.
NATIVE = r'''
import AppKit
import Darwin
@_silgen_name("csops") func csops(_ pid: pid_t, _ op: UInt32, _ p: UnsafeMutableRawPointer, _ size: Int) -> Int32
let args = Array(CommandLine.arguments.dropFirst())
let mode = args[0], wanted = args[1], paths = Set(args.dropFirst(2))
var rows = [[String:String]]()
let deadline = Date().addingTimeInterval(12)
repeat {
for app in NSWorkspace.shared.runningApplications {
    guard let id = app.bundleIdentifier, let date = app.launchDate else { continue }
    let path = app.bundleURL?.standardizedFileURL.path ?? ""
    let prefix = "\(id):\(app.processIdentifier):\(date.timeIntervalSince1970.bitPattern):"
    guard paths.contains(path) || paths.contains(where: { $0.hasPrefix("#" + prefix) }) else { continue }
    let pid = app.processIdentifier
    var bytes = [UInt8](repeating: 0, count: 20)
    guard bytes.withUnsafeMutableBytes({ csops(pid, 5, $0.baseAddress!, $0.count) }) == 0 else { continue }
    let hash = bytes.map { String(format: "%02x", $0) }.joined()
    let instance = "\(id):\(pid):\(date.timeIntervalSince1970.bitPattern):\(hash)"
    guard paths.contains(path) || paths.contains("#" + instance) else { continue }
    if mode == "quit" && instance == wanted {
        guard !app.isTerminated && app.terminate() else { exit(2) }
        let deadline = Date().addingTimeInterval(30)
        while !app.isTerminated && Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.1)) }
        exit(app.isTerminated ? 0 : 3)
    }
    if mode == "verify" {
        let identity = wanted.components(separatedBy: ";")
        if identity.first == id && identity.dropFirst().contains(hash) && !app.isTerminated {
            print(instance); exit(0)
        }
    } else { rows.append(["instance":instance,"path":path,"id":id,"hash":hash]) }
}
if mode != "verify" { break }
RunLoop.current.run(until: Date().addingTimeInterval(0.15))
} while Date() < deadline
if mode != "list" { exit(4) }
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: rows))
'''


def native_probe(paths: list[Path], *, tracked: tuple[str, ...] = (), quit_instance: str | None = None) -> list:
    value = subprocess.check_output(['/usr/bin/swift', '-', 'quit' if quit_instance else 'list',
                                     quit_instance or '-', *paths, *('#' + key for key in tracked)], input=NATIVE, text=True, timeout=60)
    return [] if quit_instance else json.loads(value)


def code_hashes(bundle: Path) -> list[str]:
    hashes = []
    for arch in ('arm64', 'x86_64'):
        probe = subprocess.run(['/usr/bin/codesign', '-dvvv', '--arch', arch, bundle], capture_output=True, text=True)
        if probe.returncode == 0 and (m := re.search(r'^CDHash=([a-f0-9]{40})$', probe.stderr, re.M)):
            hashes.append(m[1])
    if not hashes:
        raise ValueError(f'No supported signed executable identity in {bundle.name}.')
    return sorted(hashes)


def outgoing_identities(home: Path, component: str) -> dict:
    """Record verified hashes before replacing any installed file. Carry older identities forward."""
    from .stable_catalog import installed_number
    current = installed_number(home, component)
    if current is None:
        return {}
    path = build_registry(home) / component / current / 'build.json'
    identities = json.loads(path.read_text()).get('outgoingCode', {}) if path.exists() else {}
    for spec, bundle in zip(NATIVE_APPLICATIONS[component], native_bundles(home, component), strict=True):
        if not bundle.exists():
            continue
        version = format(int(bundle_info(bundle)['CFBundleVersion']), 'x')
        verify_native(bundle, spec, version)
        for digest in code_hashes(bundle):
            identities[f'{spec.identifier}:{digest}'] = version
    return identities


def row(component: str, instance: str, running: str, stable: str, reason: str, impact: str, actionable: bool) -> dict:
    return dict(component=component, instance=instance, runningBuild=running, stableBuild=stable,
                reason=reason, impact=impact, actionable=actionable)


def native_rows(home: Path, component: str, target: str) -> list[dict]:
    path = build_registry(home) / component / target / 'build.json'
    if not path.exists():
        return []
    record = json.loads(path.read_text())
    identities = record.get('outgoingCode', {})
    tracked = tuple(record.get('observedInstances', []))
    if not identities:
        return []
    paths = native_bundles(home, component)
    expected = {str(path): spec.identifier for path, spec in zip(paths, NATIVE_APPLICATIONS[component], strict=True)}
    return [row(component, app['instance'], running, target, 'Earlier signed application is still running.',
                'Quit and reopen the application; save open work first.', True)
            for app in native_probe(paths, tracked=tracked) if (expected.get(app['path']) == app['id'] or app['instance'] in tracked) and
            (running := identities.get(f"{app['id']}:{app['hash']}")) and running != target]


def activate(home: Path, component: str, target: str, instance: str, running: str, *, update_catalog: bool = True) -> dict:
    from .stable_catalog import installed_number, refresh
    if component not in NATIVE_APPLICATIONS or not all(browser_release_number(b) for b in (target, running)):
        raise ValueError('Only exact native application instances support interactive restart.')
    with stable_lock(home, component):
        if installed_number(home, component) != target or not any(r['instance'] == instance and r['runningBuild'] == running
                for r in native_rows(home, component, target)):
            raise ValueError('The instance or stable selection changed. Refresh before restarting.')
        for spec, bundle in zip(NATIVE_APPLICATIONS[component], native_bundles(home, component), strict=True):
            if instance.partition(':')[0] != spec.identifier:
                continue
            verify_native(bundle, spec, target)
            record = json.loads((build_registry(home) / component / target / 'build.json').read_text())
            if code_hashes(bundle) != record.get('installedCode', {}).get(spec.identifier):
                raise ValueError('The selected bundle no longer matches the installed signed release.')
            native_probe([bundle], tracked=(instance,), quit_instance=instance)
            subprocess.run(['/usr/bin/open', '-g', bundle], check=True)
            wanted = ';'.join([spec.identifier, *record['installedCode'][spec.identifier]])
            replacement = subprocess.check_output(['/usr/bin/swift', '-', 'verify', wanted, bundle],
                                                  input=NATIVE, text=True, timeout=60).strip()
            if not replacement or replacement == instance:
                raise ValueError('Could not confirm a distinct instance of the newly selected application.')
            break
        else:
            raise ValueError('Unknown application instance.')
    if update_catalog:
        refresh(home)
    return {'component': component, 'instance': instance, 'replacement': replacement, 'build': target, 'status': 'reopened'}


def browser_rows(home: Path, target: str) -> list[dict]:
    # One row per process with a shared release-use lock, not one row per installed image.
    support = browser_support(home)
    guards = {str(p): p.name for p in (support / 'uses').glob('*') if browser_release_number(p.name) and p.name != target}
    if not guards:
        return []
    result = subprocess.run(['/usr/sbin/lsof', '-nP', '-Fpfln', '--', *guards], capture_output=True, text=True, timeout=10)
    if result.returncode not in (0, 1):
        raise ValueError('Cannot inspect running Browser release guards.')
    holders = set()
    pid = lock = ''
    for field in result.stdout.splitlines():
        if field.startswith('p'):
            pid, lock = field[1:], ''
        elif field.startswith('f'):
            lock = ''
        elif field.startswith('l'):
            lock = field[1:]
        elif field.startswith('n') and lock in ('R', 'r') and field[1:] in guards and pid.isdecimal():
            holders.add((pid, guards[field[1:]]))
    return [row('arbol-browser', f'guard:{build}:{pid}', build, target, 'Earlier signed Browser image is in use.',
                'Finish the Browser session normally. Its next launch uses the selected image.', False)
            for pid, build in sorted(holders)]


def driver_rows(home: Path, component: str, running: str, target: str) -> list[dict]:
    from .driver_admission import Authority, reconcile
    from .driver_payload import registered
    registry = build_registry(home)
    authority = Authority(registry, component)
    with authority.mutex():
        payload = registered(registry, component, running)
        custody = reconcile(authority, persist_unknown=False)
        if custody.unknown:
            raise ValueError('Driver custody is unknown; no restart action is safe.')
        invocations = {w['invocation'] for w in custody.writers if w['phase'] == 'active' and w['payloadSha256'] == payload.digest}
    if not invocations:
        return []
    reason = 'A Driver invocation still holds custody.'
    try:
        _driver_binding(home, component, running, target)
    except (ValueError, OSError, KeyError) as error:
        return [row(component, key, running, target, reason, f'Switch unavailable: {error}', False)
                for key in sorted(invocations)]
    return [{**row(component, key, running, target, reason,
                   'Finish current work on its original Build. Select the registered replacement only when '
                   'all required custody guards permit it. No Driver is stopped or started.', False),
             'actionKind': 'selectDriverAfterWork'} for key in sorted(invocations)]


def _driver_binding(home: Path, component: str, running: str, target: str) -> None:
    from .component_release import registered_selection
    from .driver_admission import COMPONENTS, fresh_install

    if component not in COMPONENTS or not all(browser_release_number(b) for b in (target, running)):
        raise ValueError('Expected exact Driver and numbered releases.')
    registry = build_registry(home)
    current = fresh_install(registry)
    if not current or current['phase'] != 'complete' or not any(
            entry['component'] == component and entry['build'] == running for entry in current['components']):
        raise ValueError('The selected Driver cohort changed.')
    registered_selection(registry, current, (component, target))


def switch_after_work(home: Path, component: str, target: str, instance: str, running: str) -> dict:
    """Expedite the already durable release request, never terminate or relaunch an invocation."""
    from .component_release import select_driver
    from .driver_admission import fresh_install
    from .stable_catalog import refresh

    _driver_binding(home, component, running, target)
    if not any(r['instance'] == instance and r.get('actionKind') == 'selectDriverAfterWork'
               for r in driver_rows(home, component, running, target)):
        raise ValueError('The invocation cannot be verified; refresh the tray.')
    for delay in (1, 2, 4, 8, 15):
        time.sleep(delay)
        current = fresh_install(build_registry(home))
        if current and current['phase'] == 'complete' and any(
                row['component'] == component and row['build'] == target for row in current['components']):
            return {'status': 'selected', 'component': component, 'build': target}
        _driver_binding(home, component, running, target)
        if driver_rows(home, component, running, target):
            continue
        # Guarded selection rechecks the full cohort under its existing deployment locks.
        result = select_driver(home, component, target)
        refresh(home)
        return result
    return {'status': 'awaitingSelection', 'component': component, 'build': target,
            'detail': 'Work continues; the registered release remains queued for guarded maintenance.'}
