"""Preparation receipts guard layered prover patches and reject stale edited trees."""
import hashlib
import json
import re
import subprocess
from pathlib import Path


def fingerprint(files):
    state = hashlib.sha256()
    for name, file in sorted(files.items()):
        state.update(name.encode() + b'\0' + file.read_bytes())
    return state.hexdigest()


# The threaded module is an addition: its patch, lock and pin have their own identity, so
# that adding or changing them does not make the default modules or their release stale.
THREADS_FILES = ('threads.patch', 'threads.Cargo.lock')
THREADS_PIN = 'threads_patch_sha256'


def default_pins(data):
    """The bytes of pins.json without the threads pin, which is its last entry."""
    return re.sub(rb',\n  "' + THREADS_PIN.encode() + rb'": "[^"]*"(?=\n}\s*$)', b'', data)


def source_digest(directory):
    state = hashlib.sha256()
    for file in sorted(directory.rglob('*')):
        relative = file.relative_to(directory)
        if '.git' in relative.parts or 'target' in relative.parts or file.name == '.wasm-patches-complete':
            continue
        if file.is_file():
            state.update(str(relative).encode() + b'\0')
            state.update(hashlib.sha256(file.read_bytes()).digest())
    return state.hexdigest()


def check_receipt(marker, patch_digest, trees):
    if not marker.exists():
        return False
    try:
        receipt = json.loads(marker.read_text())
    except json.JSONDecodeError as error:
        raise RuntimeError('Unsupported prepared source receipt; use fresh prepared source directories') from error
    if receipt['patches_sha256'] != patch_digest:
        raise RuntimeError('Prover patch set changed; use fresh prepared source directories')
    actual = {name: source_digest(tree) for name, tree in trees.items()}
    if receipt['trees'] != actual:
        raise RuntimeError('Prepared prover sources changed; use fresh prepared source directories')
    return True


def write_receipt(marker, patch_digest, trees):
    marker.write_text(json.dumps({'patches_sha256': patch_digest,
                                 'trees': {name: source_digest(tree) for name, tree in trees.items()}}, indent=2) + '\n')


def require_pristine(trees):
    """First receipts must originate from pristine pins, never adopted dirty trees."""
    for name, tree in trees.items():
        status = subprocess.check_output(
            ['git', '-C', str(tree), 'status', '--porcelain', '--untracked-files=all', '--ignored'],
            text=True)
        if status:
            raise RuntimeError(f'Unreceipted {name} sources are dirty; use fresh prepared source directories')

# V1 memory/tradeoff/kernel layers are retained as historical research artifacts.
# They cannot be installed into the active V2 runtime.
PROVER_PROFILES = {'prover': 'proving', 'prover-baseline': 'proving-baseline',
                   'prover-threads': 'proving-threads'}

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Print the isolated prover profile directory')
    parser.add_argument('mode', choices=PROVER_PROFILES)
    print(PROVER_PROFILES[parser.parse_args().mode])
