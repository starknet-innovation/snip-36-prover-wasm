"""Release packaging must be deterministic and refuse inconsistent CI evidence."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('package_release', ROOT / 'scripts/package-release.py')
package_release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package_release)

IDENTITY = {'pins': 'p', 'patches': 'q'}
THREADS = {'patch': 't'}
LOG = '\n'.join([
    'wasm / wasm\tSet up job\t2026-11-29T08:38:16.7141406Z Image: ubuntu-24.04',
    'wasm / wasm\tSet up job\t2026-11-29T08:38:16.7147682Z Version: 20261122.23.1',
    'wasm / wasm\tInstall pinned LLVM\t2026-11-29T08:38:47.9380084Z clang version 23.1.6 (https://github.com/llvm/llvm-project 5b10d2d)',
    'wasm / wasm\tBuild pinned executor\t2026-11-29T08:38:58.9352553Z   1.96.1-x86_64-unknown-linux-gnu installed - rustc 1.96.1 (31fca3adb 2026-06-26)',
    'wasm / wasm\tBuild pinned V2 prover\t2026-11-29T08:46:45.8183029Z   nightly-2026-01-15-x86_64-unknown-linux-gnu installed - rustc 1.94.0-nightly (86a49fd71 2026-01-14)',
])


def sha(data):
    return hashlib.sha256(data).hexdigest()


class PackageReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())

    def test_archives_depend_only_on_names_and_contents(self):
        base = self.tmp / 'files'
        self.write(base / 'a.js', 'export {}\n')
        self.write(base / 'b/c.json', '{}\n')
        first, second = self.tmp / 'one.tar.gz', self.tmp / 'two.tar.gz'
        package_release.deterministic_tar(first, base, ['a.js', 'b/c.json'])
        (base / 'a.js').touch()
        package_release.deterministic_tar(second, base, ['a.js', 'b/c.json'])
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with tarfile.open(first) as archive:
            self.assertEqual(archive.getnames(), ['a.js', 'b/c.json'])
            self.assertEqual(archive.extractfile('a.js').read(), b'export {}\n')
        self.write(base / 'a.js', 'export const changed = 1\n')
        package_release.deterministic_tar(second, base, ['a.js', 'b/c.json'])
        self.assertNotEqual(first.read_bytes(), second.read_bytes())

    def test_builds_must_be_byte_identical(self):
        for name in ['ci', 'rebuild', 'pages']:
            self.write(self.tmp / name / 'web/m.wasm', b'\0asm')
        builds = {name: self.tmp / name for name in ['ci', 'rebuild', 'pages']}
        package_release.require_identical(builds)
        self.write(self.tmp / 'pages/web/m.wasm', b'\0asm!')
        with self.assertRaisesRegex(ValueError, 'pages build differs'):
            package_release.require_identical(builds)
        self.write(self.tmp / 'pages/web/m.wasm', b'\0asm')
        self.write(self.tmp / 'rebuild/extra', b'')
        with self.assertRaisesRegex(ValueError, 'rebuild build differs'):
            package_release.require_identical(builds)

    def test_toolchain_is_read_from_the_build_log(self):
        self.assertEqual(package_release.toolchain_from_log(LOG), {
            'image': '20261122.23.1',
            'clang': 'clang version 23.1.6 (https://github.com/llvm/llvm-project 5b10d2d)',
            'rust_prover': 'rustc 1.94.0-nightly (86a49fd71 2026-01-14)',
            'rust_executor': 'rustc 1.96.1 (31fca3adb 2026-06-26)'})
        with self.assertRaisesRegex(ValueError, 'clang'):
            package_release.toolchain_from_log('\n'.join(l for l in LOG.splitlines() if 'clang' not in l))

    def test_build_environment_comes_from_the_workflow(self):
        env = package_release.workflow_env((ROOT / '.github/workflows/build-wasm.yml').read_text())
        self.assertTrue(env['WASM_CC'].endswith('/bin/clang'))
        self.assertRegex(env['LLVM_SHA256'], r'^[0-9a-f]{64}$')

    def fixture(self, proof_sha='e' * 64, stock_revision='abc'):
        root, out = self.tmp / 'repo', self.tmp / 'out'
        executor, prover, threaded = b'\0asm executor', b'\0asm prover', b'\0asm threaded'
        self.write(root / 'pins.json', json.dumps({
            'backend_release': 'v1.4.2', 'transaction_service_proving': 'abc', 'stock_evidence': 'evidence/stock.json'}))
        self.write(root / 'THIRD_PARTY_NOTICES.md', 'notices\n')
        reference = [{'name': n, 'proof_sha256': 'e' * 64, 'pie_sha256': 'f' * 64} for n in package_release.WORKLOADS]
        self.write(root / 'evidence/stock.json', json.dumps({
            'pins': {'transaction_service_proving': stock_revision}, 'workloads': reference}))
        modules = out / 'ci/browser-wasm-v2'
        self.write(modules / package_release.EXECUTOR, executor)
        self.write(modules / package_release.PROVER, prover)
        self.write(modules / package_release.THREADED, threaded)
        for name in package_release.BINDINGS:
            self.write(modules / 'web/auth' / name, name)
        records = {p: {'path': p, 'bytes': len(d), 'sha256': sha(d)}
                   for p, d in [(package_release.EXECUTOR, executor), (package_release.PROVER, prover),
                                (package_release.THREADED, threaded)]}
        self.write(modules / 'build/source-assets.json', json.dumps({
            'source_identity': IDENTITY, 'threads_identity': THREADS, 'assets': records}))
        for module, directory, name in [(m, d, n) for m, d in [(prover, 'v142-proofs'), (threaded, 'v142-threads-proofs')]
                                        for n in package_release.WORKLOADS]:
            proofs = out / 'ci/optimized-v2-proof-validation' / directory
            self.write(proofs / f'{name}.proof.json', json.dumps({'report': {
                'wasm_sha256': sha(module), 'proof_sha256': proof_sha, 'pie_sha256': 'f' * 64,
                'proof_bytes': 100, 'prove_ms': 1.6}}))
            self.write(proofs / f'{name}.verified/result.json', json.dumps({'verified': True, 'output_matches_fixture': True}))
            for kind in ['proof', 'statement']:
                self.write(proofs / f'{name}.negative-{kind}.json', json.dumps({'rejected': True, 'exit_code': 1}))
        return root, out

    def run_package(self, root, out):
        source_assets = types.SimpleNamespace(identity=lambda: IDENTITY, threads_identity=lambda: THREADS)
        with patch.object(package_release, 'load_script', return_value=source_assets):
            return package_release.package(
                release='v1.0.1', commit='c' * 40, out=out, pages_run=2,
                jobs={'run': 1, 'build': 10, 'path_rebuild': 11, 'proof': 12, 'reproducible': 13},
                completed_at='2026-11-29T00:00:00Z', toolchain=package_release.toolchain_from_log(LOG),
                env={'WASM_CC': '/opt/llvm/bin/clang', 'WASM_AR': '/opt/llvm/bin/llvm-ar',
                     'LLVM_VERSION': '23.1.6', 'LLVM_SHA256': 'd' * 64},
                date='2026-11-29', root=root)

    def test_packages_every_release_asset(self):
        assets = self.run_package(*self.fixture())
        self.assertEqual(sorted(p.name for p in assets.iterdir()), sorted(package_release.ASSET_FILES))
        for line in (assets / 'SHA256SUMS').read_text().splitlines():
            digest, name = line.split('  ')
            self.assertEqual(sha((assets / name).read_bytes()), digest)
        manifest = json.loads((assets / 'assets.json').read_text())
        self.assertEqual([a['name'] for a in manifest['assets']], ['executor.wasm', 'prover.wasm', 'threaded-prover.wasm'])
        provenance = json.loads((assets / 'build-provenance.json').read_text())
        self.assertIn('SHA-256 ' + 'd' * 64, provenance['compiler'])
        validation = json.loads((assets / 'validation.json').read_text())
        self.assertEqual(validation['build_provenance'], 'evidence/release-v1.0.1-build-provenance.json')
        self.assertEqual(validation['source_identity'], IDENTITY)

    def test_rejects_threaded_proofs_of_another_module(self):
        root, out = self.fixture()
        proof = out / 'ci/optimized-v2-proof-validation/v142-threads-proofs/balance.proof.json'
        report = json.loads(proof.read_text())
        report['report']['wasm_sha256'] = '0' * 64
        proof.write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, 'not proved with the packaged web/threaded-prover.wasm'):
            self.run_package(root, out)

    def test_rejects_proofs_that_differ_from_stock(self):
        with self.assertRaisesRegex(ValueError, 'differs from the recorded stock V2'):
            self.run_package(*self.fixture(proof_sha='0' * 64))

    def test_rejects_stock_evidence_of_another_circuit(self):
        with self.assertRaisesRegex(ValueError, 'another proving revision'):
            self.run_package(*self.fixture(stock_revision='old'))

    def test_pinned_stock_evidence_matches_the_pinned_prover(self):
        pins = json.loads((ROOT / 'pins.json').read_text())
        stock = json.loads((ROOT / pins['stock_evidence']).read_text())
        self.assertEqual(stock['pins']['transaction_service_proving'], pins['transaction_service_proving'])
        self.assertEqual([w['name'] for w in stock['workloads']], list(package_release.WORKLOADS))
        workflow = (ROOT / '.github/workflows/ci.yml').read_text()
        self.assertIn('OFFLINE_STOCK_EVIDENCE: ' + pins['stock_evidence'], workflow)

    def git_checkout(self, version='1.0.1'):
        repo = self.tmp / 'git'
        self.write(repo / 'package.json', json.dumps({'version': version}))
        self.write(repo / 'THIRD_PARTY_NOTICES.md', 'notices\n')
        git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid']
        subprocess.run([*git, 'init', '-q'], check=True)
        subprocess.run([*git, 'add', '.'], check=True)
        subprocess.run([*git, 'commit', '-qm', 'release'], check=True)
        head = subprocess.run([*git, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
        return repo, head

    def test_inputs_must_describe_the_clean_release_checkout(self):
        repo, head = self.git_checkout()
        package_release.check_inputs('v1.0.1', head, '2026-11-29', root=repo)
        cases = [(('v1.0.2', head, '2026-11-29'), 'package.json declares 1.0.1'),
                 (('v1.0.1', 'a' * 40, '2026-11-29'), 'Check out the release commit'),
                 (('v1.0.1', head, '2026-02-30'), 'YYYY-MM-DD'),
                 (('v1.0.1', head, '29/11/2026'), 'YYYY-MM-DD'),
                 (('1.0.1', head, '2026-11-29'), 'vX.Y.Z')]
        for args, message in cases:
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, message):
                package_release.check_inputs(*args, root=repo)
        (repo / 'THIRD_PARTY_NOTICES.md').write_text('edited\n')
        with self.assertRaisesRegex(ValueError, 'uncommitted changes'):
            package_release.check_inputs('v1.0.1', head, '2026-11-29', root=repo)

    def test_pages_run_must_be_a_separate_pages_workflow_run(self):
        def runs(path_for):
            return lambda api: {'head_sha': 'c' * 40, 'head_branch': 'main', 'event': 'push', 'conclusion': 'success',
                                'path': path_for[api.rsplit('/', 1)[-1]]}
        with self.assertRaisesRegex(ValueError, 'different runs'):
            package_release.fetch('c' * 40, 1, 1, self.tmp)
        ci = '.github/workflows/ci.yml'
        with patch.object(package_release, 'gh_json', side_effect=runs({'1': ci, '2': ci})), \
                self.assertRaisesRegex(ValueError, 'Run 2 is not a Pages run'):
            package_release.fetch('c' * 40, 1, 2, self.tmp)

    def test_existing_tag_must_point_at_the_release_commit(self):
        for tagged in [None, 'c' * 40]:
            with patch.object(package_release, 'existing_tag_commit', return_value=tagged):
                package_release.check_tag('v1.0.1', 'c' * 40)
        with patch.object(package_release, 'existing_tag_commit', return_value='d' * 40), \
                self.assertRaisesRegex(ValueError, 'already exists at d'):
            package_release.check_tag('v1.0.1', 'c' * 40)

    def test_rejects_a_receipt_from_other_sources(self):
        root, out = self.fixture()
        receipt = out / 'ci/browser-wasm-v2/build/source-assets.json'
        data = json.loads(receipt.read_text())
        data['source_identity'] = {'pins': 'other'}
        receipt.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'source identity'):
            self.run_package(root, out)


if __name__ == '__main__':
    unittest.main()
