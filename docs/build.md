# Building from pinned source

The current source adopts the prover of backend `v2.0.0` with `deps-v17` (SHARP 8.0.2 RC1): the transaction-service `starkware-libs/proving` monorepo at `9ec459a77b4f10589b636a54d8e0ac50c63c05c6`. The executor stays on sequencer `148de44521b49e32c5a675e287572768932cc99e`. See [the prover layers](prover-sharp-8.0.2.md) for what changed.

From this checkout, run `npm ci --ignore-scripts && npm run assets` to download and verify the [v2.2.0 modules](https://github.com/starknet-innovation/snip-36-prover-wasm/releases/tag/v2.2.0). The source tag predates this manifest update. To build both modules yourself, follow the steps below.

The default browser prover applies the backend's low-memory V2 patch (`f77c20e5…`). The [v2.2.0 release record](../evidence/release-v2.2.0.json) covers the three fixture proofs, native verification and six tamper controls. The [v2.2.0 build provenance](../evidence/release-v2.2.0-build-provenance.json) records the release commit, toolchains and byte-identical builds from two CI checkouts and Pages. For networks that require the old circuit, use the [v1.1.2 checkout](https://github.com/starknet-innovation/snip-36-prover-wasm/tree/v1.1.2).

Requirements: Git, Rust/rustup, Python 3.11+ for preparation, Python 3.10 for Cairo tooling, and LLVM clang/llvm-ar 21 or newer for the memory64 indirect-call ABI. CI uses the official LLVM 23.1.6 Linux x64 release, checked against a pinned SHA-256 in `build-wasm.yml`. The apt.llvm.org snapshot keeps only the newest build of each branch, so it cannot be pinned. Older Clang can produce a module that links successfully but fails WebAssembly validation; `build.sh` rejects it for the prover. Every CI artifact must compile, instantiate and initialize in Chromium before upload. Keep rustup's Cargo ahead of standalone Cargo installations in PATH. Dependencies stay under `build/`. Budget substantial memory and disk space for the first build.

```sh
WASM_CC=/path/to/clang WASM_AR=/path/to/llvm-ar PYTHON310=python3.10 ./scripts/build.sh executor
WASM_CC=/path/to/clang WASM_AR=/path/to/llvm-ar ./scripts/build.sh prover
npm ci --ignore-scripts
npm run assets
npm test
npm run demo:build
npm run demo:test
npm run demo:test:live
node scripts/prover-smoke.mjs
npm run serve
```

Preparation verifies exact commits, the upstream virtual-OS program hash, the portability patches, the complete executor manifest mirror, and the committed locks. The prover comes from one monorepo. After browser portability changes, preparation applies the byte-identical `patches/prover/low-memory-v2.patch` from the pinned backend revision, checked against `pins.json`, and then this repository's `patches/prover/wasm-pool.patch`, also checked, which makes the column pool allocate exact sizes on WASM. The backend patch includes striped commitments/reconstruction, pooled interpolation, tiled Merkle construction, lazy preprocessing, bounded buffer lifetimes and the upstream SIMD/FFT safety fixes. V1 patches are not applied. Browser changes provide an in-memory output-preimage sink, worker-local witness execution, the memory64 host ABI and target portability. Circuit constraints, blinding rows, preprocessed roots, bootloader, proof header and security parameters remain upstream V2 defaults.

The executor uses Cairo 2.22.0, which accepts Sierra up to 1.10.0, with the native64 Sierra fallthrough encoding preserved on wasm32. Classes declared with older compilers must still compile to the compiled class hash committed in state. [The validation record](../evidence/cairo-2.22-executor-validation.json) compares both compilers on 13 Sepolia classes: the 11 Sierra 1.4.0 to 1.8.0 classes (STRK and ETH tokens, account classes, the CoinFlip contracts) produce identical compiled class hashes that match their on-chain class leaves, the two Sierra 1.10.0 classes compile only with 2.22.0 and match theirs, and all three recorded fixtures replay to byte-identical PIEs. Other classes are untested; a class whose recompilation differs fails authentication instead of executing. Its Cairo 0 compiler remains the checksum-pinned compiler-only 0.14.3a3 variant; signing is disabled there. Python requirements are pinned in `patches/executor/python-requirements.txt`. The prover and native verifier build with nightly-2026-11-30. The executor and its wasm-bindgen 0.2.105 CLI build with Rust 1.96.1 (`executor_rust` in `pins.json`), the release selected by the pinned sequencer's own `rust-toolchain.toml`: Cairo 2.22's dependencies need rustc 1.95 or newer. Both targets need the Wasm C compiler for zstd. wasm-bindgen-cli-support 0.2.105 orders its generated `__wbindgen_cast_*` imports by HashMap iteration, so identical executor input produced differently ordered modules between CI runs; `scripts/prepare-wasm-bindgen.py` builds the checksum-pinned 0.2.105 CLI with `patches/wasm-bindgen/cast-order.patch`, which backports upstream's later sort. Import names and JS glue are unchanged. The pinned OS program build script also needed two browser-only changes in `v2.patch`: it serializes the embedded Cairo source map from a sorted map, and it rewrites the absolute paths the Cairo 0 compiler records in the embedded programs' `debug_info` filenames. The virtual OS's random temporary directory becomes `/virtual-os-cairo-root/`, the in-checkout OS source root becomes `/starknet-os-cairo-root/`, and the compiler virtualenv's cairo-lang library directory becomes `/cairo-lang/`. The program hash excludes `debug_info`. The prover's `proving.patch` likewise gates two test-fixture path helpers in `circuit_cairo_verifier` behind that crate's `test-utils` feature: they embed `env!("CARGO_MANIFEST_DIR")`, which `--remap-path-prefix` does not rewrite, so the checkout path changed the ThinLTO `.llvm.<hash>` symbol suffixes in the prover's `name` section even though its code was identical. With these changes, the same pinned toolchain on the same platform produces byte-identical modules, from any checkout path. CI enforces this: the `reproducible` job builds every pull request and main commit twice, the second time from another checkout path, and fails unless both module artifacts match byte for byte. It does not cover other platforms or toolchains. Both builds share one runner image and toolchain set, so the weekly `release-rebuild.yml` workflow also rebuilds the latest release tag with the current build workflow and fails unless the modules and source-build receipt match the published release byte for byte. That catches toolchain or runner drift before the next release.

Each source build writes its module hashes and source identity to `build/source-assets.json`. `npm run assets` verifies that receipt against current pins, both patch sets, the module bytes and generated executor bindings. A stale or incomplete receipt fails; rebuild both modules after changing pins or patches. With no source receipt, the downloader requires the committed release evidence to match the current source identity before downloading. The current manifest selects v2.2.0 as recorded in `evidence/release-v2.2.0.json`. Earlier stock modules cannot be substituted for this optimized profile. Compiler/platform differences can change Wasm bytes, so source receipts are separate from release checksums.

To upgrade an existing prepared checkout, preserve any trees with changed patch receipts (including `build/proving`) elsewhere before rebuilding. Preparation refuses unexpected revisions or changed patch fingerprints and does not reset a developer's checkout. A fresh checkout can also be prepared separately with `python3 scripts/prepare-sources.py executor --build-dir build/check-v2` (or `prover` / `native`).

`patches/executor` mirrors every Cargo manifest in the browser dependency closure for Dependabot. CI checks manifests and resolves identical dependency identities, edges, features and target conditions with `--locked`. See the [resolver instructions](../patches/executor/README.md).

Optional native verification uses an unpatched V2 checkout and its upstream lock; only the CLI example is added:

```sh
./scripts/build.sh native
build/target-native/release/examples/spike_native verify proof.bin output_preimage.json artifacts/native-verification
```

The native example also supports `prove PIE OUTPUT_PREIMAGE_JSON OUTPUT_DIR`. Signing credentials are unnecessary for these builds; `build.sh` rejects `STARKNET_PRIVATE_KEY`.

The default Sepolia CoinFlip configuration points to the deployed V2 bank. It requires PROOF2 and the new virtual-OS hash and exposes `get_proof_profile`; the frontend verifies that profile on-chain. The original V1 bank remains in `web/legacy-live-config.json` and the `play.html?bank=v1` recovery view. Publishing assets does not migrate bank state. Deployment and accepted V2 settlement evidence are in `evidence/v2-bank-deployment.json`; historical V1 receipts remain separate.

V2 blinding is unchanged: upstream derives the recursive circuit blinding seed from the Cairo proof trace root. The retained Web Crypto host ABI was not invoked in the recorded V2 run (see its zero random-call counter); no alternative seed or blinding rule was introduced.

## Threaded prover (optional)

`prover-threads` builds a second prover module for the same circuit. It uses several threads, SIMD and 32-bit memory, so it runs in browsers without memory64.

```sh
WASM_CC=/path/to/clang WASM_AR=/path/to/llvm-ar ./scripts/build.sh prover-threads --install
npm run demo:build
```

- **Source.** `build/proving-threads` holds the default prover's patches plus `patches/prover/threads.patch`, checked against `threads_patch_sha256` in `pins.json`, with its own lock `threads.Cargo.lock`. Constraints, blinding, preprocessed roots, proof header and security parameters are unchanged.
- **Proofs.** For the same PIE the module must produce the same proof bytes as the default prover. CI proves all three fixtures with it and requires the stock bytes, native verification and rejection of tampered proofs and statements.
- **Requirements.** The page must be cross-origin isolated: `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: require-corp`, or `credentialless` where the browser supports it. Its Worker scripts need the same embedder policy. `npm run serve` sends these headers. GitHub Pages cannot, so the build is not offered there. `same-origin` also cuts the link to pop-up windows, so a page that opens a wallet or a sign-in window should prove on a separate page, or use `Document-Isolation-Policy: isolate-and-require-corp` instead of both headers. That one keeps the link and its Workers inherit it. Chromium has it since 137 on computers and 146 on Android according to [MDN's compatibility data](https://github.com/mdn/browser-compat-data/pull/30939); Chromium 159 on Linux was tested here. With a content security policy, the page and the prover Worker's own response need `worker-src 'self'` and `script-src 'self' 'wasm-unsafe-eval'`.
- **Lower memory (since v2.2.0).** Trace columns and lookup tables hold mostly small numbers, so the module keeps them packed in as many bits as they need and unpacks them where they are read. It commits trace columns in batches and keeps the state of each leaf's hash between them, instead of holding every column's coefficients. Neither changes a committed value. The balance fixture used 1.51 GB of WASM linear memory instead of 2.25 GB on a 4-core Linux machine, and took about a tenth longer (63 s instead of 57 s).
- **Many threads (since v2.3.0).** On WebAssembly the standard allocator has one lock and a waiting thread spins on it, so some steps ran slower with 8 threads than with 4. Each thread now keeps its own lists of free blocks of up to 32 KiB. The field multiplication is expanded where it is used. On an Apple M3 Max with 8 threads, a proof took 20.0 s instead of 30.6 s in Chrome 160 (medians of three), and 25.5 s instead of 34.6 s in Firefox 162 (one run each), with the same proof bytes and about the same memory. With 16 threads a Linux machine used 5% more memory (one run each). Lists of free blocks are never given back, so memory can grow slowly when one instance proves several times (1.54 GiB to 1.60 GiB over six proofs). The prover Worker here proves once and closes; do the same in your own.
- **FFT on x86 (since v2.3.1).** v2.3.0 also expanded the multiplication in FFT loops that work on 16 field elements at a time. Those loops need more vector registers than x86 has, so on a 4-core Intel Xeon with 4 threads v2.3.0 was slower than v2.2.0 (109.2 s instead of 101.0 s). The main FFT loops now work on 4 elements at a time, and the reduction uses WebAssembly's own `u32x4.min_u`. On that machine a proof took 90.3 s instead of 105.9 s with v2.2.0. On a busy Apple M3 Max in Chrome 160 it took 20.1 s instead of 20.9 s with v2.3.0 with 8 threads, and 32.8 s instead of 35.1 s with 4 threads (medians of three). Runs in Firefox varied too much to compare. The other figures are medians of five, and each comparison was run in one session, so compare only within a pair. The proof bytes are the same. The timed module also held step timers that the released one does not. AMD processors and phones were not tested.
- **Memory.** The module can address just under 4 GiB, and browsers can end a page well before that. The build picker shows the balance fixture's measurement. When memory runs out the error has the code `out_of_memory` if the module or the browser reports it. The operating system can also end the whole page, which no error can report.
- **Threads.** The default is the number of cores, at least two and at most four. The run controller and the prover Worker accept `threads` from 1 to 16. The stacks of the added threads are heap blocks of 8 MiB; the lowest 64 KiB are checked before a proof is returned, and the report records `pool_stack_used_bytes`. The report records `prover_threads` and `runtime`.
- **Identity.** The threads patch, lock and pin are left out of the default source identity, so they do not make the default modules or their receipt stale. Once the threaded module is installed, the source receipt records them as `threads_identity`, and a change to them then needs a rebuild of that module.

`web/threaded-prover.mjs` hashes the module, starts one Worker per thread and stays responsive, so a failure in any thread rejects the proof and ends the others. Terminating the prover Worker ends them too.

Not tested in CI: Safari and Firefox, and workloads other than the three fixtures. Not tested here: on-chain settlement of a proof from this module.

## Publishing a browser release

Release modules are CI's unmodified artifact of the release commit, never a local build.

1. Merge a pull request that bumps `package.json` to the new version.
2. Wait for the CI and Pages runs of that merge commit on `main` to pass.
3. Check out the merge commit and package the release:

   ```sh
   python3 scripts/package-release.py vX.Y.Z --commit SHA --ci-run CI_RUN_ID --pages-run PAGES_RUN_ID --date YYYY-MM-DD
   ```

   The script requires both runs to be the push of that commit to `main` and every required CI job to have passed. It downloads the module and proof-validation artifacts and requires the CI build, the second-checkout build and the Pages build to be byte-identical. It also requires the three proofs to equal the stock V2 proofs in the record that `stock_evidence` in `pins.json` names. The threaded module must pass the same checks. It then writes the eleven release assets to `build/release-vX.Y.Z/assets` and checks them with `scripts/check-release-profile.py`. It publishes nothing.
4. Write the release notes and create a draft with the `gh release create` command the script prints. Review the draft, then publish it.
5. In a follow-up pull request, copy `assets.json`, `validation.json` (as `evidence/release-vX.Y.Z.json`) and `build-provenance.json` (as `evidence/release-vX.Y.Z-build-provenance.json`) into the repository, and update the release and its asset list (which includes `threaded-prover.wasm`) in `scripts/assets.mjs`, `tests/assets.test.mjs`, the README and this document.

## Integration with the current UI and V1 research

The latest wallet connection/network-switch behavior, stake validation, saved-round loading, settlement waits/timeouts, receipt module hashes, live memory stages, and cache-versioned frontend remain enabled. The build picker retains both cards; its V1 memory card is disabled because that module cannot prove the V2 circuit. Device RAM never selects the incompatible module. The supported card uses the optimized V2 default; old memory-card measurements remain explicitly V1 history.

Source builds preserve path remapping and content-addressed modules under `build/wasm/`. `prover-baseline` builds stock V2 in `build/proving-baseline` with its own target directory and content-addressed output. It cannot install over the optimized default; use its output path explicitly for comparisons. V1 memory/tradeoff/kernel modes fail before compilation or installation. Their patches, research notes and results remain historical artifacts. The V2 profile is validated independently; the V1 research modes remain historical.

Preparation receipts check the complete prepared source trees as well as patch identities. Native preparation rejects implementation edits outside the committed diagnostic example. CI checks that both browser and native cryptographic packages resolve from the exact V2 monorepo revision with matching package versions.

`demo:build` generates a runtime module manifest from the verified source-build receipt. Every browser proof hashes the loaded bytes against that manifest, allowing platform-specific source builds while retaining module provenance. A legacy or mismatched runtime profile fails closed.

## v1.4.2 optimization validation (releases up to v1.1.2)

See [the adoption evidence](../evidence/backend-v1.4.2-validation.json) for module identity, browser memory/time samples, stock proof equality and unchanged native verifier results. These are single-worker offline measurements of the balance and two CoinFlip fixtures. They establish compatibility for those statements; they do not establish a CPU speedup, arbitrary concurrent proving safety or a fresh on-chain settlement. The program hash, proof version, circuit root, blinding and verifier are unchanged. Backend's scoped [SIMD/FFT safety report](https://github.com/starknet-innovation/snip-36-prover-backend/blob/v1.4.2/vendor/low-memory-prover/SAFETY-REVIEW-V2-2026-11-12.md) describes the imported fixes and its validation scope.
