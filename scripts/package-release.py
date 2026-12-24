"""Package a browser release from the CI artifacts of its release commit.

Run from a checkout of the release commit, after CI and Pages have built it:

    python3 scripts/package-release.py v1.2.3 --commit SHA --ci-run ID --pages-run ID

The script downloads the CI, second-checkout and Pages module artifacts and the
proof-validation artifact, requires all three module builds to be byte-identical
and every required CI job to have passed, then writes the release assets
(modules, bindings, manifest, provenance, validation, proof archive, pins,
notices and SHA256SUMS) to build/release-<tag>/assets and checks them with
scripts/check-release-profile.py. It publishes nothing.
"""
import argparse
import datetime
import gzip
import hashlib
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = 'starknet-innovation/snip-36-prover-wasm'
TAG = re.compile(r'^v\d+\.\d+\.\d+$')
EXECUTOR = 'web/auth/browser_virtual_os_bg.wasm'
PROVER = 'web/sequencer-prover.wasm'
THREADED = 'web/threaded-prover.wasm'
BINDINGS = ('browser_virtual_os.js', 'browser_virtual_os.d.ts', 'browser_virtual_os_bg.wasm.d.ts')
WORKLOADS = ('balance', 'coinflip-heads', 'coinflip-tails')
JOBS = {'build': 'wasm / wasm', 'path_rebuild': 'wasm-rebuild / wasm',
        'proof': 'proof-compatibility', 'reproducible': 'reproducible'}
ASSET_FILES = ('executor.wasm', 'prover.wasm', 'threaded-prover.wasm', 'executor-bindings.tar.gz', 'assets.json',
               'build-provenance.json', 'validation.json', 'proof-validation.tar.gz',
               'pins.json', 'THIRD_PARTY_NOTICES.md', 'SHA256SUMS')


def load_script(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / filename)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / 'scripts'))
    spec.loader.exec_module(module)
    return module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tree_digests(base):
    return {str(p.relative_to(base)): sha256(p.read_bytes()) for p in sorted(base.rglob('*')) if p.is_file()}


def require_identical(builds):
    """Every build must contain exactly the same files with the same bytes."""
    (first_name, first), *others = builds.items()
    reference = tree_digests(first)
    if not reference:
        raise ValueError(f'{first_name} build is empty')
    for name, path in others:
        if tree_digests(path) != reference:
            raise ValueError(f'{name} build differs from the {first_name} build')


def deterministic_tar(destination, base, members):
    """gzip'd tar whose bytes depend only on member names and contents."""
    with open(destination, 'wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as zipped, \
            tarfile.open(fileobj=zipped, mode='w', format=tarfile.PAX_FORMAT) as archive:
        for member in members:
            info = tarfile.TarInfo(member)
            info.size, info.mode, info.mtime = (base / member).stat().st_size, 0o644, 0
            with open(base / member, 'rb') as handle:
                archive.addfile(info, handle)


def workflow_env(workflow_text):
    """The build job's environment from build-wasm.yml (simple KEY: value lines)."""
    env = {}
    for key in ('CARGO_BUILD_JOBS', 'LLVM_VERSION', 'LLVM_SHA256', 'WASM_CC', 'WASM_AR', 'PYTHON310'):
        match = re.search(rf'^\s+{key}:\s*(\S+)\s*$', workflow_text, re.M)
        if match:
            env[key] = match.group(1).strip('"\'')
    for key in ('WASM_CC', 'WASM_AR'):
        if key not in env:
            raise ValueError(f'{key} is not set in build-wasm.yml')
    return env


def toolchain_from_log(log):
    """Runner image and compiler versions as the build job printed them."""
    # `gh run view --log` prints "job<TAB>step<TAB>timestamp text"; job names contain spaces.
    lines = [line.split('\t', 2)[-1] for line in log.splitlines()]
    lines = [re.sub(r'^\d{4}-\d\d-\d\dT\S+Z ', '', line).strip() for line in lines]
    image = next((lines[i + 1].split('Version:', 1)[1].strip() for i, line in enumerate(lines[:-1])
                  if line.startswith('Image: ubuntu-24.04') and 'Version:' in lines[i + 1]), None)
    clang = next((m.group(0) for line in lines for m in [re.match(r'(?:Ubuntu )?clang version .+', line)] if m), None)
    rustc = [m.group(1) for line in lines for m in [re.search(r'installed - (rustc \S+ \(.+\))$', line)] if m]
    prover = next((r for r in rustc if 'nightly' in r), None)
    executor = next((r for r in rustc if 'nightly' not in r), None)
    missing = [name for name, value in (('runner image', image), ('clang', clang),
                                        ('prover rustc', prover), ('executor rustc', executor)) if not value]
    if missing:
        raise ValueError('Build log does not show: ' + ', '.join(missing))
    return {'image': image, 'clang': clang, 'rust_prover': prover, 'rust_executor': executor}


def package(*, release, commit, out, pages_run, jobs, completed_at, toolchain, env, date, root=ROOT):
    """Write the release assets from downloaded artifacts; returns the assets directory."""
    if not TAG.match(release):
        raise ValueError(f'Unexpected release tag: {release}')
    modules_dir, proofs = out / 'ci/browser-wasm-v2', out / 'ci/optimized-v2-proof-validation'
    assets_dir = out / 'assets'
    assets_dir.mkdir(parents=True)
    source_assets = load_script('source_assets', 'source-assets.py')
    receipt = json.loads((modules_dir / 'build/source-assets.json').read_text())
    if receipt['source_identity'] != source_assets.identity():
        raise ValueError('CI receipt does not match the source identity of this checkout; check out the release commit')
    pins = json.loads((root / 'pins.json').read_text())

    def record(path):
        data = (modules_dir / path).read_bytes()
        return {'path': path, 'bytes': len(data), 'sha256': sha256(data)}

    modules = {path: record(path) for path in (EXECUTOR, PROVER, THREADED)}
    for path, value in modules.items():
        if receipt['assets'].get(path) != value:
            raise ValueError(f'CI receipt does not describe {path}')

    # Proofs from these modules must equal the stock V2 proofs recorded for the pinned circuit. A release
    # that changes the circuit cannot be compared with the release before it, so pins.json names the record.
    current = pins['stock_evidence']
    stock = json.loads((root / current).read_text())
    if stock['pins']['transaction_service_proving'] != pins['transaction_service_proving']:
        raise ValueError(f'{current} records stock proofs of another proving revision')
    reference = {w['name']: w for w in stock['workloads']}
    if receipt['threads_identity'] != source_assets.threads_identity():
        raise ValueError('CI receipt does not match the threads patch of this checkout')

    def validate(name, prover, directory):
        base = proofs / directory
        report = json.loads((base / f'{name}.proof.json').read_text())['report']
        native = json.loads((base / f'{name}.verified/result.json').read_text())
        negative = {k: json.loads((base / f'{name}.negative-{k}.json').read_text()) for k in ('proof', 'statement')}
        if report['wasm_sha256'] != modules[prover]['sha256']:
            raise ValueError(f'{name} was not proved with the packaged {prover}')
        if not (native['verified'] and native['output_matches_fixture']):
            raise ValueError(f'{name} did not pass native verification')
        if not all(n['rejected'] for n in negative.values()):
            raise ValueError(f'{name} tamper controls were not all rejected')
        if (report['proof_sha256'], report['pie_sha256']) != (reference[name]['proof_sha256'], reference[name]['pie_sha256']):
            raise ValueError(f'{name} proof or PIE differs from the recorded stock V2 result in {current}')
        return {'name': name, 'pie_sha256': report['pie_sha256'], 'proof_sha256': report['proof_sha256'],
                'proof_bytes': report['proof_bytes'], 'prove_ms': round(report['prove_ms']),
                'native_verified': True, 'output_matches_fixture': True, 'byte_identical_to_stock_v2': True,
                'negative_controls': {k: {'rejected': True, 'exit_code': n['exit_code']} for k, n in negative.items()}}

    workloads = [validate(name, PROVER, 'v142-proofs') for name in WORKLOADS]
    threaded_workloads = [validate(name, THREADED, 'v142-threads-proofs') for name in WORKLOADS]

    shutil.copy(modules_dir / EXECUTOR, assets_dir / 'executor.wasm')
    shutil.copy(modules_dir / PROVER, assets_dir / 'prover.wasm')
    shutil.copy(modules_dir / THREADED, assets_dir / 'threaded-prover.wasm')
    deterministic_tar(assets_dir / 'executor-bindings.tar.gz', modules_dir / 'web/auth', BINDINGS)
    deterministic_tar(assets_dir / 'proof-validation.tar.gz', proofs,
                      sorted(str(p.relative_to(proofs)) for p in proofs.rglob('*') if p.is_file()))

    url = f'https://github.com/{REPOSITORY}'
    run = f'{url}/actions/runs/{jobs["run"]}'
    compiler = toolchain['clang']
    if 'LLVM_SHA256' in env:
        compiler += (f', official LLVM-{env["LLVM_VERSION"]}-Linux-X64.tar.zst release asset, '
                     f'SHA-256 {env["LLVM_SHA256"]}')
    manifest = {'release': release, 'repository': REPOSITORY,
                'assets': [{'name': 'executor.wasm', **modules[EXECUTOR]}, {'name': 'prover.wasm', **modules[PROVER]},
                           {'name': 'threaded-prover.wasm', **modules[THREADED]}],
                'release_status': 'published', 'backend_release': pins['backend_release']}
    manifest['assets'] = [{k: a[k] for k in ('name', 'path', 'bytes', 'sha256')} for a in manifest['assets']]
    native_verifier = {'source_revision': pins['transaction_service_proving'], 'upstream_implementation_unchanged': True,
                       'build': './scripts/build.sh native in the proof-compatibility job of the same CI run'}
    provenance = {
        'release': release, 'release_commit': commit, 'source_ref': f'refs/tags/{release}',
        'source_url': f'{url}/tree/{commit}',
        'build_origin': "GitHub Actions CI run on the push of the release commit to main; the attached modules and "
                        "bindings are that run's browser-wasm-v2 artifact, unmodified. The Pages workflow built the "
                        "same commit independently and produced byte-identical files.",
        'ci_run': run, 'build_job': f'{run}/job/{jobs["build"]}', 'proof_job': f'{run}/job/{jobs["proof"]}',
        'independent_rebuild': f'{url}/actions/runs/{pages_run}',
        'path_rebuild_job': f'{run}/job/{jobs["path_rebuild"]}', 'reproducible_job': f'{run}/job/{jobs["reproducible"]}',
        'build_recorded_at': completed_at,
        'platform': f'GitHub-hosted ubuntu-24.04 x86_64 (image {toolchain["image"]})',
        'compiler': compiler,
        'rust': {'prover': toolchain['rust_prover'], 'executor_and_wasm_bindgen': toolchain['rust_executor']},
        'workflow': '.github/workflows/build-wasm.yml',
        'commands': ['./scripts/build.sh executor', './scripts/build.sh prover',
                     './scripts/build.sh prover-threads --install', 'python3 scripts/source-assets.py verify'],
        'environment': {k: env[k] for k in ('CARGO_BUILD_JOBS', 'WASM_CC', 'WASM_AR', 'PYTHON310') if k in env},
        'reproducibility': "Three builds of this commit produced byte-identical modules, bindings and receipts: the CI "
                           "build, the CI reproducible job's second build from a different checkout path "
                           "(rebuild/second-checkout), and the Pages workflow build. Byte equality is expected only "
                           "with the same pinned toolchains on the same platform.",
        'source_build_receipt': receipt, 'pins': pins, 'native_verifier': native_verifier}
    validation = {
        'release': release, 'date': date, 'source_base_commit': commit, 'source_ref': f'refs/tags/{release}',
        'build_provenance': f'evidence/release-{release}-build-provenance.json', 'pins': pins,
        'source_identity': receipt['source_identity'],
        'threads_identity': receipt['threads_identity'], 'modules': modules, 'native_verifier': native_verifier,
        'checks': {'ci_run': run, 'all_ci_jobs_passed': True, 'javascript_and_python_tests_passed': True,
                   'source_modules_and_bindings_verified': True, 'demo_build_passed': True,
                   'chromium_module_initialization_passed': True, 'recorded_round_replay_passed': True,
                   'wallet_ui_scenarios_passed': True, 'worker_boundaries_and_module_substitution_passed': True,
                   'all_three_executor_replays_passed': True, 'all_three_proofs_equal_stock_and_verify_natively': True,
                   'all_three_threaded_proofs_equal_stock_and_verify_natively': True,
                   'all_tamper_controls_rejected_normally': True, 'independent_pages_build_byte_identical': True,
                   'second_checkout_path_build_byte_identical': True},
        'workloads': workloads, 'threaded_workloads': threaded_workloads,
        'network_transactions_submitted': 0, 'new_bank_deployed': False,
        'scope': f'CI source build of the exact {release} commit, rebuilt byte-identically from a second checkout path '
                 'in CI and by the Pages workflow. Offline Chromium replay and proof generation for all three fixtures '
                 'in CI, byte equality with the recorded stock V2 proofs, independent native verification and '
                 'tamper controls. No fresh on-chain or mainnet validation is claimed.'}
    (assets_dir / 'assets.json').write_text(json.dumps(manifest, indent=2) + '\n')
    (assets_dir / 'build-provenance.json').write_text(json.dumps(provenance, indent=1) + '\n')
    (assets_dir / 'validation.json').write_text(json.dumps(validation, indent=2) + '\n')
    shutil.copy(root / 'pins.json', assets_dir / 'pins.json')
    shutil.copy(root / 'THIRD_PARTY_NOTICES.md', assets_dir / 'THIRD_PARTY_NOTICES.md')
    names = sorted(p.name for p in assets_dir.iterdir())
    (assets_dir / 'SHA256SUMS').write_text(''.join(f'{sha256((assets_dir / n).read_bytes())}  {n}\n' for n in names))
    return assets_dir


def gh(*args):
    return subprocess.run(['gh', *args], check=True, capture_output=True, text=True).stdout


def gh_json(path):
    return json.loads(gh('api', path))


def existing_tag_commit(release):
    """Commit an existing remote tag points at, or None if the tag does not exist yet."""
    result = subprocess.run(['gh', 'api', f'repos/{REPOSITORY}/git/ref/tags/{release}'], capture_output=True, text=True)
    if result.returncode != 0:
        if 'Not Found' in result.stdout + result.stderr:
            return None
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    target = json.loads(result.stdout)['object']
    while target['type'] == 'tag':  # annotated tag
        target = gh_json(f'repos/{REPOSITORY}/git/tags/{target["sha"]}')['object']
    return target['sha']


def check_tag(release, commit):
    """gh release create reuses an existing tag and ignores --target, so it must already point at commit."""
    tagged = existing_tag_commit(release)
    if tagged is not None and tagged != commit:
        raise ValueError(f'Tag {release} already exists at {tagged}, not {commit}')


def fetch(commit, ci_run, pages_run, out):
    """Check both runs, download their artifacts and read the build metadata."""
    if ci_run == pages_run:
        raise ValueError('The CI and Pages runs must be different runs')
    for run_id, workflow, path in ((ci_run, 'CI', '.github/workflows/ci.yml'),
                                   (pages_run, 'Pages', '.github/workflows/pages.yml')):
        run = gh_json(f'repos/{REPOSITORY}/actions/runs/{run_id}')
        if run['path'] != path:
            raise ValueError(f'Run {run_id} is not a {workflow} run ({path})')
        if run['head_sha'] != commit or run['head_branch'] != 'main' or run['event'] != 'push':
            raise ValueError(f'{workflow} run {run_id} is not the push of {commit} to main')
        if run['conclusion'] != 'success':
            raise ValueError(f'{workflow} run {run_id} did not succeed')
    listed = gh_json(f'repos/{REPOSITORY}/actions/runs/{ci_run}/jobs?per_page=100')['jobs']
    by_name = {job['name']: job for job in listed}
    jobs = {'run': ci_run}
    for key, name in JOBS.items():
        job = by_name.get(name)
        if not job or job['conclusion'] != 'success':
            raise ValueError(f'CI job "{name}" did not succeed')
        jobs[key] = job['id']
    downloads = ((ci_run, 'browser-wasm-v2', 'ci/browser-wasm-v2'),
                 (ci_run, 'optimized-v2-proof-validation', 'ci/optimized-v2-proof-validation'),
                 (ci_run, 'browser-wasm-v2-rebuild', 'rebuild'),
                 (pages_run, 'browser-wasm-v2', 'pages'))
    for run_id, name, directory in downloads:
        gh('run', 'download', str(run_id), '--repo', REPOSITORY, '--name', name, '--dir', str(out / directory))
    require_identical({'CI': out / 'ci/browser-wasm-v2', 'second-checkout': out / 'rebuild', 'Pages': out / 'pages'})
    log = gh('run', 'view', str(ci_run), '--repo', REPOSITORY, '--job', str(jobs['build']), '--log')
    completed_at = by_name[JOBS['build']]['completed_at']
    return jobs, completed_at, toolchain_from_log(log)


def check_inputs(release, commit, date, root=ROOT):
    """Arguments must name the clean checkout of the release commit that declares this version."""
    if not TAG.match(release) or not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Expected a vX.Y.Z tag and a full 40-character commit SHA')
    try:
        if not re.fullmatch(r'\d{4}-\d\d-\d\d', date):
            raise ValueError
        datetime.date.fromisoformat(date)
    except ValueError:
        raise ValueError(f'Expected a YYYY-MM-DD release date, got {date!r}') from None
    version = json.loads((root / 'package.json').read_text())['version']
    if release != f'v{version}':
        raise ValueError(f'package.json declares {version}; bump it before releasing {release}')
    git = ['git', '-C', str(root)]
    head = subprocess.run([*git, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    if head != commit:
        raise ValueError(f'Check out the release commit first (HEAD is {head})')
    # Notices, pins, evidence and the workflow are read from the working tree.
    dirty = subprocess.run([*git, 'status', '--porcelain', '--untracked-files=no'],
                           check=True, capture_output=True, text=True).stdout
    if dirty:
        raise ValueError('The checkout has uncommitted changes to tracked files:\n' + dirty)


def check_profile(assets_dir, release):
    """Run check-release-profile.py on a temporary checkout that selects the new release."""
    with tempfile.TemporaryDirectory() as temporary:
        tree = Path(temporary) / 'tree'
        subprocess.run(['git', '-C', str(ROOT), 'worktree', 'add', '--quiet', '--detach', str(tree), 'HEAD'], check=True)
        try:
            shutil.copy(assets_dir / 'assets.json', tree / 'assets.json')
            shutil.copy(assets_dir / 'validation.json', tree / f'evidence/release-{release}.json')
            shutil.copy(assets_dir / 'build-provenance.json', tree / f'evidence/release-{release}-build-provenance.json')
            subprocess.run([sys.executable, 'scripts/check-release-profile.py'], cwd=tree, check=True)
        finally:
            subprocess.run(['git', '-C', str(ROOT), 'worktree', 'remove', '--force', str(tree)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('release', help='release tag, for example v1.2.3')
    parser.add_argument('--commit', required=True, help='full SHA of the release commit on main')
    parser.add_argument('--ci-run', required=True, type=int, help='CI workflow run for the push of the release commit')
    parser.add_argument('--pages-run', required=True, type=int, help='Pages workflow run for the same push')
    parser.add_argument('--date', required=True, help='release date, YYYY-MM-DD')
    parser.add_argument('--out', type=Path, help='output directory (default build/release-<tag>)')
    args = parser.parse_args()
    try:
        check_inputs(args.release, args.commit, args.date)
    except ValueError as error:
        parser.error(str(error))
    out = args.out or ROOT / f'build/release-{args.release}'
    if out.exists():
        parser.error(f'{out} already exists; remove it first')
    check_tag(args.release, args.commit)
    jobs, completed_at, toolchain = fetch(args.commit, args.ci_run, args.pages_run, out)
    env = workflow_env((ROOT / '.github/workflows/build-wasm.yml').read_text())
    assets_dir = package(release=args.release, commit=args.commit, out=out, pages_run=args.pages_run,
                         jobs=jobs, completed_at=completed_at, toolchain=toolchain, env=env, date=args.date)
    check_profile(assets_dir, args.release)
    command = ['gh', 'release', 'create', args.release, '--repo', REPOSITORY, '--draft', '--target', args.commit,
               '--title', f'{args.release} — ...', '--notes-file', 'NOTES.md',
               *(str(assets_dir / name) for name in ASSET_FILES)]
    print(f'\nPackaged {args.release} in {assets_dir}. Write the release notes, then draft it with:\n'
          f'  {shlex.join(command)}')


if __name__ == '__main__':
    main()
