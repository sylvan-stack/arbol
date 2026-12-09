"""Package the merged revision in a private checkout. Installation never requests a restart."""

import fcntl
import json
import os
import re
import signal
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from arbol_installation.paths import build_registry

from .candidates import allocate_run, archive_build, candidate_lease
from .config import NATIVE_APPLICATIONS, Locations, component_name, default_repository
from .driver_admission import COMPONENTS as DRIVERS
from .promotion import (
    BROWSER,
    check_candidate,
    check_installed_compatibility,
    check_stable_install_paths,
    install_app,
    install_browser,
    install_tools,
    stable_lock,
)
from .service import Stop, build_component, check_stable_source, now
from .stable_catalog import refresh


def register_driver(home: Path, run: Path, folder: Path, component: str, build: str, commit: str) -> str:
    from .driver_admission import canonical, deployment_mutex, fresh_install, sha256
    from .driver_payload import verify_gate
    from .driver_registration import register_candidates
    from .driver_replacement import _bound_packages
    from .driver_state import _immutable

    registry = build_registry(home)
    with deployment_mutex(registry):
        current = fresh_install(registry)
        gate = verify_gate(registry)
        if not current or current['phase'] != 'complete' or current['gateSha256'] != gate.digest:
            raise ValueError('A verified complete Driver cohort is required.')
        packages = _bound_packages(registry, home, current, gate)
        updated = register_candidates([folder], registry, installed=packages, leased_run=run)
        receipt = {'version': 1, 'component': component, 'build': build, 'sourceCommit': commit,
                   'installedAt': now(), 'session': str(uuid.uuid4()), 'beforeSha256': sha256(canonical(current)),
                   'payloadSha256': updated[component].digest}
        _immutable(registry / component / build / 'release-install.json', canonical(receipt))
        return receipt['installedAt']


def registered_selection(registry: Path, current: dict, target: tuple[str, str]) -> dict:
    from .driver_admission import canonical, read, sha256
    from .driver_payload import registered
    from .service import browser_production_high_water

    name, build = target
    receipt = read(registry / name / build / 'release-install.json')
    payload = registered(registry, name, build)
    if (receipt['beforeSha256'] != sha256(canonical(current)) or receipt['component'] != name or
            receipt['build'] != build or receipt['payloadSha256'] != payload.digest or
            int(build, 16) != browser_production_high_water(str(registry / name / '.stable-high-water'))):
        raise ValueError('Driver release or its installed cohort changed. Rebuild before selection.')
    check_stable_source(Path.home(), name, receipt['sourceCommit'])
    return {name: payload}


def select_driver(home: Path, component: str, build: str) -> dict:
    from .driver_admission import read
    from .driver_replacement import replace_installed

    if component not in DRIVERS or not re.fullmatch('[1-9a-f][0-9a-f]{0,15}', build):
        raise ValueError('Expected a numbered Driver release.')
    registry = build_registry(home)
    receipt = read(registry / component / build / 'release-install.json')
    replace_installed(registry, receipt['session'], [], installed_release=(component, build))
    return {'component': component, 'build': build, 'status': 'selected'}


def attempt_driver_selection(home: Path, component: str, build: str) -> dict:
    try:
        select_driver(home, component, build)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        return {'selectionState': 'awaitingSelection', 'selectionDetail': str(error)}
    return {'selectionState': 'selected'}


def retry_driver_selections(home: Path) -> list[dict]:
    """Maintenance may select an installed package once custody clears; it never starts a Driver."""
    from .driver_admission import fresh_install
    registry = build_registry(home)
    current = fresh_install(registry)
    if not current or current['phase'] != 'complete':
        return []
    results = []
    for row in current['components']:
        component = row['component']
        targets = [p.parent.name for p in (registry / component).glob('*/release-install.json')
                   if re.fullmatch('[1-9a-f][0-9a-f]{0,15}', p.parent.name) and
                   int(p.parent.name, 16) > int(row['build'], 16)]
        if targets:
            build = max(targets, key=lambda n: int(n, 16))
            results.append({'component': component, 'build': build, **attempt_driver_selection(home, component, build)})
    return results


def catalog_after_install(home: Path, reply: dict) -> dict:
    try:
        refresh(home)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        reply['catalogError'] = str(error)
    return reply


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(['/usr/bin/git', '-C', root, *args], text=True).strip()


def release(component: str, values: dict[str, str]) -> dict:
    from arbol_installation.paths import prepare_private

    from .promotion import LEGACY_UNITS
    component_name(component)
    if component not in {*LEGACY_UNITS, BROWSER}:
        raise ValueError('This component has no immutable release recipe.')
    home = Path.home()
    check_stable_install_paths(home, component)
    directory = prepare_private(build_registry(home) / component, home)
    if directory.resolve(strict=True) != directory or directory.stat().st_uid != os.getuid():
        raise ValueError('The release registry must be a physical owner directory.')
    fd = os.open(directory / '.component-release.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb'):
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError('Invalid component release lock.')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _release(home, component, values)


def installed_reply(component: str, build: str, commit: str, installed: str) -> dict:
    return {'component': component, 'build': build, 'sourceCommit': commit, 'status': 'installed',
            'installedAt': installed, 'transactionId': f'{component}@{build}'}


def prior_release(home: Path, component: str, commit: str) -> dict | None:
    from .driver_admission import read
    from .stable_catalog import installed_number
    root = build_registry(home) / component
    if component in DRIVERS:
        for path in sorted(root.glob('*/release-install.json'), key=lambda p: int(p.parent.name, 16), reverse=True):
            receipt = read(path)
            if receipt['sourceCommit'] == commit:
                build = path.parent.name
                if receipt['component'] != component or receipt['build'] != build:
                    raise ValueError('The installed Driver receipt differs from the release.')
                from .driver_payload import registered
                if registered(root.parent, component, build).digest != receipt['payloadSha256']:
                    raise ValueError('The registered Driver payload differs from the release.')
                reply = installed_reply(component, build, commit, receipt['installedAt'])
                return {**reply, **attempt_driver_selection(home, component, build)}
    elif build := installed_number(home, component):
        path = root / build / 'build.json'
        if path.is_file():
            record = json.loads(path.read_text())
            if (record.get('component') == component and record.get('build') == build and
                    record.get('source', {}).get('commit') == commit and record.get('installedAt')):
                return installed_reply(component, build, commit, record['installedAt'])
    return None


def published_tip(repository: Path) -> str:
    # Fetch only the configured upstream branch. Never publish refs or negotiate private local tips.
    git(repository, '-c', 'fetch.negotiationAlgorithm=noop', 'fetch', '--no-tags', '--no-recurse-submodules',
        'origin', 'refs/heads/main:refs/remotes/origin/main')
    return git(repository, 'rev-parse', '--verify', 'refs/remotes/origin/main^{commit}')


def prevent_regression(home: Path, component: str, repository: Path, commit: str) -> None:
    from .driver_admission import fresh_install, read
    from .driver_payload import registered
    from .stable_catalog import installed_number
    registry = build_registry(home)
    commits = set()
    if component in DRIVERS:
        current = fresh_install(registry)
        if current:
            for row in current['components']:
                if row['component'] == component:
                    commits.add(registered(registry, component, row['build']).descriptor['source']['commit'])
        for path in (registry / component).glob('*/release-install.json'):
            commits.add(read(path)['sourceCommit'])
    elif number := installed_number(home, component):
        path = registry / component / number / 'build.json'
        if path.exists():
            record = json.loads(path.read_text())
            commits.add(record['source']['commit'])
        elif component == BROWSER:
            from .service import browser_release_receipt
            commits.add(browser_release_receipt(home, number)['source'])
        else:
            raise ValueError('Cannot prove ancestry of the selected stable release.')
    for previous in commits:
        if not isinstance(previous, str) or not re.fullmatch('[a-f0-9]{40}', previous) or subprocess.run(
                ['/usr/bin/git', '-C', repository, 'merge-base', '--is-ancestor', previous, commit]).returncode:
            raise ValueError('Release revision would regress or diverge from an installed release.')


def checkout_commit(destination: Path, source: Path, commit: str) -> None:
    subprocess.run(['/usr/bin/git', 'init', '--quiet', destination], check=True)
    git(destination, 'fetch', '--quiet', '--no-tags', '--depth=1', source.as_uri(), commit)
    git(destination, 'checkout', '--quiet', '--detach', commit)


def _release(home: Path, component: str, values: dict[str, str]) -> dict:
    from .cli import browser_reviewed_commit
    canonical = Path(default_repository(component)).resolve(strict=True)
    source = Path(values.get('--repo', canonical)).expanduser().resolve(strict=True)
    root = Path(git(source, 'rev-parse', '--show-toplevel'))
    prefix = source.relative_to(root)
    if (git(source, 'rev-parse', '--path-format=absolute', '--git-common-dir') !=
            git(canonical, 'rev-parse', '--path-format=absolute', '--git-common-dir') or
            prefix != canonical.relative_to(Path(git(canonical, 'rev-parse', '--show-toplevel')))):
        raise ValueError('The source must be the configured component or a linked checkout of it.')
    tip = published_tip(canonical)
    commit = values.get('--commit', tip)
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('An exact merged commit is required.')
    review = values.get('--browser-release')
    if component == BROWSER:
        published_review = published_tip(home / 'Artifacts/forester')
        review = review or published_review
        approved = browser_reviewed_commit(home, review)
        commit = values.get('--commit', approved)
        if approved != commit:
            raise ValueError('The published Browser review does not authorize this release revision.')
    elif review:
        raise ValueError('--browser-release requires arbol-browser.')
    subprocess.run(['/usr/bin/git', '-C', canonical, 'merge-base', '--is-ancestor', commit, tip], check=True)
    check_stable_source(home, component, commit)
    prevent_regression(home, component, canonical, commit)
    if prior := prior_release(home, component, commit):
        return catalog_after_install(home, prior)
    run = allocate_run(home, component)
    print(f'Temporary build output: {run}', file=sys.stderr, flush=True)
    with candidate_lease(run, component, home, building=True) as lease:
        stop = Stop()
        stop.lease = lease
        stop.workspace = run
        checkout = run / 'source'
        # No working files, private branch refs, or remote credentials.
        checkout_commit(checkout, root, commit)
        paths = Locations(str(run / 'registry'), str(run / 'bin'), str(checkout / prefix))
        previous = {sig: signal.signal(sig, lambda *_: stop.request()) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            record = build_component(component, paths, stop, stable_candidate=True, browser_release_review=review)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        archive_build(home, run, component, record['build'])
        if record['status'] != 'working':
            raise ValueError(f"Packaging failed for {component}@{record['build']}; inspect its build.log in {run}.")
        build = record['build']
        folder = Path(paths.registry) / component / build
        record, _, _ = check_candidate(folder)
        if record['source']['commit'] != commit:
            raise ValueError('The packaged source changed.')
        check_stable_install_paths(home, component)
        observed: list[tuple[str, str]] = []
        outcome: dict = {'selectionState': 'selected'}
        if component not in DRIVERS:
            with stable_lock(home, component) as registry:
                check_stable_source(home, component, commit)
                prevent_regression(home, component, canonical, commit)
                check_installed_compatibility(home, record)
                target = registry / build
                if os.path.lexists(target):
                    raise ValueError('The numbered stable release is occupied.')
                record['installedAt'] = record['promotedAt'] = now()
                if component in NATIVE_APPLICATIONS:
                    from .release_activation import code_hashes, outgoing_identities
                    record['installedCode'] = {spec.identifier: code_hashes(folder / (spec.name + '.app'))
                                               for spec in NATIVE_APPLICATIONS[component]}
                    record['outgoingCode'] = outgoing_identities(home, component)
                    from .config import native_bundles
                    from .release_activation import native_probe
                    if record['outgoingCode']:
                        from .stable_catalog import installed_number
                        previous_record = registry / str(installed_number(home, component)) / 'build.json'
                        try:
                            tracked = tuple(json.loads(previous_record.read_text()).get('observedInstances', []))
                            observed = [(app['instance'], old) for app in native_probe(
                                native_bundles(home, component), tracked=tracked)
                                if (old := record['outgoingCode'].get(f"{app['id']}:{app['hash']}"))]
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            outcome['activationInspectionError'] = str(error)
                            # No trustworthy pre-install instance: install without launching anything.
                    record['observedInstances'] = [instance for instance, _ in observed]
                    install_app(home, folder, target, record, close_running=False)
                elif component == BROWSER:
                    policy = checkout
                    if tip != commit:
                        policy = run / 'delivery-policy'
                        checkout_commit(policy, root, tip)
                    install_browser(home, folder, target, record, policy_repo=policy / prefix)
                else:
                    install_tools(home, folder, target, record)
        if component in DRIVERS:
            # Layout-2 registration is signed/digest-bound and has its own locks. Never publish
            # a shell launcher, drain custody, or change a Driver's provider independently.
            record['installedAt'] = register_driver(home, run, folder, component, build, commit)
            # Do not close admission behind running work. If the cohort is busy the package stays
            # installed; selection can be retried after that work relinquishes custody.
            outcome.update(attempt_driver_selection(home, component, build))
        if observed:
            from .release_activation import activate
            activations = []
            for instance, running in observed:
                try:
                    result = activate(home, component, build, instance, running, update_catalog=False)
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    result = {'instance': instance, 'status': 'notConfirmed', 'detail': str(error)}
                activations.append(result)
            outcome['activations'] = activations
    return catalog_after_install(home, {**installed_reply(component, build, commit, record['installedAt']), **outcome})
