"""Check the exact release patch and isolation between optimized/stock preparation."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('prepare', ROOT / 'scripts/prepare-sources.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class LowMemoryV2(unittest.TestCase):
    def test_reviewed_release_patch_is_exact(self):
        pins = json.loads((ROOT / 'pins.json').read_text())
        self.assertEqual(pins['backend_release'], 'v2.0.0')
        self.assertEqual(pins['prover_profile'], 'low-memory-v2')
        self.assertEqual(pins['low_memory_patch_sha256'],
                         'f77c20e574838651a48dd6cb3c46347de03d9b2ffc10444e74d518deb9e8c751')
        self.assertEqual(hashlib.sha256((ROOT / 'patches/prover/low-memory-v2.patch').read_bytes()).hexdigest(),
                         pins['low_memory_patch_sha256'])

    def test_wasm_pool_patch_is_pinned_and_changes_only_the_pool(self):
        pins = json.loads((ROOT / 'pins.json').read_text())
        data = (ROOT / 'patches/prover/wasm-pool.patch').read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), pins['wasm_pool_patch_sha256'])
        lines = data.decode().splitlines()
        self.assertEqual([line for line in lines if line.startswith('+++ ')], [
            '+++ b/crates/stwo/src/prover/backend/simd/column.rs',
            '+++ b/crates/stwo/src/prover/mempool.rs'])
        added = [line for line in lines if line.startswith('+') and not line.startswith('+++')]
        self.assertEqual(sum('cfg!(target_family = "wasm")' in line for line in added), 2)

    def test_threads_patch_is_pinned_and_outside_the_default_identity(self):
        names = prepare.THREADS_FILES
        pins = json.loads((ROOT / 'pins.json').read_text())
        for name in names:
            self.assertTrue((ROOT / 'patches/prover' / name).is_file(), name)
        self.assertEqual(hashlib.sha256((ROOT / 'patches/prover/threads.patch').read_bytes()).hexdigest(),
                         pins['threads_patch_sha256'])

    def test_layered_preparation_is_repeatable_and_rejects_stock_receipts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'proving'
            source.mkdir()
            subprocess.run(['git', 'init', '-q', str(source)], check=True)
            (source / 'lib.rs').write_text('upstream\n')
            subprocess.run(['git', '-C', str(source), 'add', '.'], check=True)
            subprocess.run(['git', '-C', str(source), '-c', 'user.name=Test',
                            '-c', 'user.email=test@example.com', 'commit', '-qm', 'pin'], check=True)
            patches = root / 'patches'
            patches.mkdir()
            def replacement(before, after):
                return f'diff --git a/lib.rs b/lib.rs\n--- a/lib.rs\n+++ b/lib.rs\n@@ -1 +1 @@\n-{before}\n+{after}\n'
            (patches / 'proving.patch').write_text(replacement('upstream', 'portable'))
            optimization = patches / 'low-memory-v2.patch'
            optimization.write_text(replacement('portable', 'optimized'))
            pool = patches / 'wasm-pool.patch'
            pool.write_text(replacement('optimized', 'exact'))
            (patches / 'lock').write_text('reviewed lock\n')
            with tarfile.open(patches / 'vendor.tar.gz', 'w:gz'):
                pass
            expected = hashlib.sha256(optimization.read_bytes()).hexdigest()
            threads = patches / 'threads.patch'
            threads.write_text(replacement('exact', 'threaded'))
            (patches / 'threads.lock').write_text('threads lock\n')
            pins = {'threads_patch_sha256': hashlib.sha256(threads.read_bytes()).hexdigest(),
                    'low_memory_patch_sha256': expected,
                    'wasm_pool_patch_sha256': hashlib.sha256(pool.read_bytes()).hexdigest()}
            def run(low_memory):
                prepare.prepare_browser(source, patches, 'proving.patch', 'lock',
                                        'vendor.tar.gz', low_memory=low_memory)
            with patch.object(prepare, 'PINS', pins):
                run(True)
                self.assertEqual((source / 'lib.rs').read_text(), 'exact\n')
                run(True)
                with self.assertRaisesRegex(RuntimeError, 'patch set changed'):
                    run(False)
                with patch.object(prepare, 'PINS', {**pins, 'low_memory_patch_sha256': '0' * 64}):
                    with self.assertRaisesRegex(ValueError, 'reviewed backend release'):
                        run(True)
                with patch.object(prepare, 'PINS', {**pins, 'wasm_pool_patch_sha256': '0' * 64}):
                    with self.assertRaisesRegex(ValueError, 'WASM pool patch'):
                        run(True)
                # The threads patch does not touch a default tree, and cannot be added to one.
                original = threads.read_bytes()
                threads.write_bytes(original + b'\n')
                run(True)
                threads.write_bytes(original)
                def run_threads(tree):
                    prepare.prepare_browser(tree, patches, 'proving.patch', 'threads.lock',
                                            'vendor.tar.gz', low_memory=True, threads=True)
                with self.assertRaisesRegex(RuntimeError, 'patch set changed'):
                    run_threads(source)
                threaded = root / 'proving-threads'
                subprocess.run(['git', 'clone', '-q', str(source), str(threaded)], check=True)
                run_threads(threaded)
                self.assertEqual((threaded / 'lib.rs').read_text(), 'threaded\n')
                self.assertEqual((threaded / 'Cargo.lock').read_text(), 'threads lock\n')
                with patch.object(prepare, 'PINS', {**pins, 'threads_patch_sha256': '0' * 64}):
                    with self.assertRaisesRegex(ValueError, 'Threads patch'):
                        run_threads(threaded)
                (source / 'lib.rs').write_text('edited\n')
                with self.assertRaisesRegex(RuntimeError, 'sources changed'):
                    run(True)
