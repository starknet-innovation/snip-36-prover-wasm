#!/usr/bin/env bash
# Compare retained browser proofs against the backend tag's native check-v2 harness.
set -euo pipefail
cd "$(dirname "$0")/.."
backend=${1:?Usage: compare-backend.sh BACKEND_REPO CORPUS_DIR BROWSER_RESULTS_DIR}
corpus=${2:?Missing prepared corpus}
results=${3:?Missing browser results}
for name in balance coinflip-heads coinflip-tails; do
  test -s "$corpus/$name.pie.zip" && test -s "$results/$name.proof.bin" || {
    echo "Missing PIE or browser proof for $name" >&2
    exit 1
  }
done
work=$(mktemp -d "$PWD/build/backend-check.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
pin() { python3 -c 'import json,sys; print(json.load(open("pins.json"))[sys.argv[1]])' "$1"; }
revision=$(pin backend)
tag=$(pin backend_release)
if [[ $(git -C "$backend" rev-parse "refs/tags/$tag^{commit}") != "$revision" ]]; then
  echo "Backend tag $tag differs from pins.json" >&2
  exit 1
fi
git -C "$backend" archive "$revision" vendor/low-memory-prover/{check-v2,proving-v2.patch} | tar -x -C "$work"
vendor="$work/vendor/low-memory-prover"
cmp "$vendor/proving-v2.patch" patches/prover/low-memory-v2.patch
git -C build/native-prover archive "$(pin transaction_service_proving)" | tar -x -C "$work"
(cd "$work" && git init -q && git apply "$vendor/proving-v2.patch" && git apply --reverse --check "$vendor/proving-v2.patch")
python3 - "$vendor/check-v2" "$work" <<'PY'
import json,sys
from pathlib import Path
check,root=map(Path,sys.argv[1:])
manifest=(check/'Cargo.toml.in').read_text()
for name in ['privacy_prove','privacy_circuit_verify']:
    key='@PRIVACY_PROVE@' if name=='privacy_prove' else '@PRIVACY_VERIFY@'
    manifest=manifest.replace(key,json.dumps(str(root/'crates'/name)))
(check/'Cargo.toml').write_text(manifest)
PY
target="$PWD/build/target-backend"
cargo +"$(pin rust)" build --release --locked --manifest-path "$vendor/check-v2/Cargo.toml" --target-dir "$target"
for name in balance coinflip-heads coinflip-tails; do
  "$target/release/low-memory-v2-check" "$corpus/$name.pie.zip" "$work/$name.proof"
  cmp "$work/$name.proof" "$results/$name.proof.bin"
  shasum -a 256 "$results/$name.proof.bin"
done
