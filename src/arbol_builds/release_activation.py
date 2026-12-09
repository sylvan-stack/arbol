"""Live restart inventory. A selection, receipt, lease path or stopped PID alone is not an instance."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from arbol_installation.paths import build_registry

from .config import NATIVE_APPLICATIONS, bundle_info, native_bundles
from .promotion import stable_lock, verify_native
from .service import release_number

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


def native_probe(paths: list[Path], *, tracked: tuple[str, ...] = (), quit_instance: str | None = None) -> list[dict[str, Any]]:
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


def outgoing_identities(home: Path, component: str) -> dict[str, Any]:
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


def row(component: str, instance: str, running: str, stable: str, reason: str, impact: str, actionable: bool) -> dict[str, Any]:
    return dict(component=component, instance=instance, runningBuild=running, stableBuild=stable,
                reason=reason, impact=impact, actionable=actionable)


def native_rows(home: Path, component: str, target: str) -> list[dict[str, Any]]:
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


def activate(home: Path, component: str, target: str, instance: str, running: str, *, update_catalog: bool = True) -> dict[str, Any]:
    from .stable_catalog import installed_number, refresh
    if component not in NATIVE_APPLICATIONS or not all(release_number(b) for b in (target, running)):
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
