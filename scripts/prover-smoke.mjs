// Check the actual module before uploading or publishing a browser build.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import { startServer } from "./server.mjs";

const server = await startServer(0);
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  const result = await page.evaluate(async () => {
    const { loadMemory64 } = await import("./sequencer-memory64.mjs");
    const { runtimeBuildIdentity } = await import("./prover-builds.mjs");
    const api = await loadMemory64("./sequencer-prover.wasm", (message) => {
      throw Error(message);
    }, () => {}, await runtimeBuildIdentity("standard"));
    api.init();
    return { ...api.identity, ...api.memory() };
  });
  const check = (label, value) => {
    assert.match(value.wasm_sha256, /^[a-f0-9]{64}$/);
    assert.ok(value.wasm_linear_memory_bytes > 0);
    console.log(label + " compiled, instantiated and initialized:", JSON.stringify(value));
  };
  check("Memory64 prover", result);
  const threaded = await page.evaluate(async () => {
    const manifest = await (await fetch("./demo-data/prover-assets.json")).json();
    if (!manifest.builds.threads) return null;
    const { loadThreadedProver } = await import("./threaded-prover.mjs");
    const api = await loadThreadedProver("./threaded-prover.wasm", (message) => {
      throw Error(message);
    }, () => {}, manifest.builds.threads);
    try {
      await api.init();
      return { ...api.identity, ...(await api.memory()) };
    } finally {
      api.close();
    }
  });
  // Optional in a local build. CI must have it.
  if (threaded) check("Threaded prover", threaded);
  else if (process.argv.includes("--require-threads")) throw Error("The threaded prover is missing");
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
