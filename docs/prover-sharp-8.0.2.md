# V2 browser prover, SHARP 8.0.2 RC1 circuit

StarkWare moved the V2 recursive circuit to a new preprocessed root. A gateway on the new circuit
refuses proofs of the old one with `INVALID_PROOF` and `Unknown preprocessed root`. Sepolia has done so
since 22 December 2026. Browser releases through v1.1.2 produce old-circuit proofs. Browser v2.0.0 and later
produce new-circuit proofs. This breaks proof compatibility even though the JavaScript API stays
the same. Applications serving both kinds of network need both modules.

| | Up to v1.1.2 | From v2.0.0 |
| --- | --- | --- |
| Proving revision | `e0035ffc8` | `9ec459a77` |
| Proof header (version, circuit root) | `02040009 8446bd35...` | `02040060 52890aec...` |
| Virtual-OS program, `PROOF2` | unchanged | unchanged |

The full header is `PROOF_HEADER` in `web/prover-profile.mjs`. The worker messages and the WASM exports
are unchanged.

## Layers

`patches/prover/proving.patch` is the browser portability layer for proving revision
`9ec459a77b4f10589b636a54d8e0ac50c63c05c6`: output transport, target support, worker-local execution,
memory64 ABI, allocation metrics and the 16 bit lane change below.

`patches/prover/low-memory-v2.patch` is copied byte for byte from backend `v2.0.0` at
`0e378d3a2c27e2efe5856f9e77b05604ec466de9`, path `vendor/low-memory-prover/proving-v2.patch`. SHA-256:
`f77c20e574838651a48dd6cb3c46347de03d9b2ffc10444e74d518deb9e8c751`. Preparation checks the digest and applies the patch after portability.

Starting with v2.0.1, preparation verifies `patches/prover/wasm-pool.patch` against
`wasm_pool_patch_sha256` in `pins.json` and applies it after the backend patch.
It changes only [column pool allocation on WASM](#column-pool-on-wasm).

The executor does not move. It stays on sequencer `148de44521` and Cairo 2.22.0. `prover_sequencer` in
`pins.json` names the sequencer that selects this proving revision. Both have the same virtual-OS
program hash.

`zip` 9.9.0 is vendored with one changed manifest line: `flate2` uses its `rust_backend` instead of
`zlib-rs`, which does not build for wasm64 with the pinned nightly.

## 16 bit lanes on WASM

The pinned nightly (LLVM 23) miscompiles part of the witness generation for wasm64. In the
`blake_compress` opcode a 32 bit word is cut to 16 bits and shifted right by 9, and the module lost the
cut: it produced 128, which no 16 bit value can give, and stopped at a range-check lookup. The former
proving revision fails the same way when it is built with this nightly, and nightly-2026-03-16 (LLVM 22)
fails too. The former nightly-2026-01-15 (LLVM 21) does not, but cannot build the new dependencies. A
reduced reproduction has not been found, so nothing is reported upstream yet.

On WASM, `PackedUInt16` therefore keeps its values in 32 bit lanes that never exceed `0xFFFF`. Other
targets keep `u16` lanes. No range check is removed. `test_packed_uint16_matches_u16` compares every
operation with scalar `u16`; proofs are also compared byte for byte with the unpatched native prover,
which does not contain this change.

## Column pool on WASM

The low-memory patch allocates many column buffers with room for the next size, about double, so that a
later request can grow them in place. On native systems, reserved pages can stay unbacked until first use.
In WASM, reserved capacity counts toward linear memory, which never shrinks. With the new circuit it cost about 1.5 GB.

On WASM, `BaseColumnPool::take_or_alloc` requests the exact size for new buffers.
When a buffer is shortened, `release_spare` calls `shrink_to_fit` so the allocator can reuse
the extra space. The allocator may briefly hold both buffers if it has to copy the data.
Native builds retain the original allocation and page release behavior.

## Memory and time

Each fixture ran once per build in headless Chromium on one Apple silicon Mac with 36 GB of RAM.
Timing varies between runs. Sampled RSS sums memory across Chromium processes and can count
shared pages more than once. See the measurement records for [v1.1.2](../evidence/backend-v1.4.2-validation.json),
[v2.0.0](../evidence/backend-main-9f8b033-validation.json) and
[v2.0.1](../evidence/prover-v2.0.1-validation.json).

| Fixture | Metric | v1.1.2 | v2.0.0 | v2.0.1 |
| --- | --- | --- | --- | --- |
| balance | WASM memory | 3.20 GB | 4.92 GB | 3.34 GB |
| | Chromium processes, sampled RSS | 3.95 GB | 5.62 GB | 4.05 GB |
| | Prove | 71 s | 98 s | 99 s |
| coinflip-heads | WASM memory | 3.21 GB | 4.92 GB | 3.34 GB |
| | Chromium processes, sampled RSS | 3.97 GB | 5.65 GB | 2.73 GB |
| | Prove | 72 s | 105 s | 133 s |
| coinflip-tails | WASM memory | 3.22 GB | 4.92 GB | 3.34 GB |
| | Chromium processes, sampled RSS | 3.07 GB | 5.66 GB | 3.00 GB |
| | Prove | 76 s | 101 s | 124 s |

Earlier measurements of a larger workload used three runs per module in the same installed Chrome. These runs used the original pool patch candidate and were separate from the fixture rebuild above.

| | v1.1.2 | v2.0.0 | v2.0.1 |
| --- | --- | --- | --- |
| WASM memory | 3.57 GB | 4.91 GB | 3.38 GB |
| Renderer peak footprint | 3.81 GB | 5.09 to 5.13 GB | 3.56 to 3.58 GB |
| Prove, with start | 103 to 105 s | 123 to 124 s | 123 to 125 s |

Computers with 8 GB or 16 GB of memory have not been tested.

## Reproduce the offline proof checks

After building both browser modules and the native verifier as described in [build.md](build.md), use
fresh artifact directories:

```sh
node scripts/offline-proof.mjs prepare artifacts/v142-corpus
module_sha=$(shasum -a 256 web/sequencer-prover.wasm | cut -d ' ' -f 1)
OFFLINE_STOCK_EVIDENCE=evidence/backend-main-9f8b033-validation.json node scripts/offline-proof.mjs prove artifacts/v142-corpus web/sequencer-prover.wasm "$module_sha" build/target-native/release/examples/spike_native artifacts/v142-proofs
```

This requires the exact proof bytes of the unpatched native prover for all three fixtures, verifies each
with the unpatched native verifier, and requires a changed proof and a changed statement to be refused.
CI runs the same checks. The stock hashes and the measurements are in
[the validation record](../evidence/backend-main-9f8b033-validation.json); `stock_evidence` in
`pins.json` names it, and `scripts/package-release.py` compares a release with it.

For a second comparison against the optimized Rust backend, use a local backend repository
containing the v2.0.0 tag. The script checks the tag commit and patch bytes, builds the tag's
locked native `check-v2` harness without the browser patches, and compares each verified proof
byte for byte with the Chromium output.

```sh
scripts/compare-backend.sh ../snip-36-prover-backend artifacts/v142-corpus artifacts/v142-proofs
```
