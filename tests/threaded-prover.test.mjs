import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  checkedRange32, errorCode, loadThreadedProver, memoryViews, proverThreads, stackUsed, threadImports,
} from "../web/threaded-prover.mjs";

const empty = new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0]);
const identity = (bytes) => ({ bytes: bytes.length, sha256: createHash("sha256").update(bytes).digest("hex") });
// A module with one import: `from.name`, a function without parameters.
function importing(from, name) {
  const text = (s) => [s.length, ...Buffer.from(s)];
  const body = [1, ...text(from), ...text(name), 0, 0];
  return new WebAssembly.Module(new Uint8Array([...empty, 1, 4, 1, 0x60, 0, 0, 2, body.length, ...body]));
}
const shared = () => new WebAssembly.Memory({ initial: 1, maximum: 4, shared: true });

test("memory32 pointers are unsigned and ranges stay inside the memory", () => {
  assert.deepEqual(checkedRange32(-65536, 16, 2 ** 32 - 1), [2 ** 32 - 65536, 16]);
  assert.deepEqual(checkedRange32(2 ** 31, 0, 2 ** 31), [2 ** 31, 0]);
  for (const [ptr, len, size] of [[7, 2, 8], [-1, 2, 2 ** 32], [0, -1, 8], [0.5, 1, 8], [2 ** 32, 0, 2 ** 33], [0n, 1, 8]])
    assert.throws(() => checkedRange32(ptr, len, size), /pointer\/length/);
});

test("thread count is two to four unless the caller sets it", () => {
  assert.deepEqual([null, 1, 3, 4, 12].map((cores) => proverThreads(undefined, cores)), [2, 2, 3, 4, 4]);
  assert.equal(proverThreads(1), 1);
  for (const bad of [0, 17, 1.5, "4", null]) assert.throws(() => proverThreads(bad), /thread count/);
});

test("results are copied out of shared memory and views follow growth", () => {
  const memory = shared(), { view, copy, text } = memoryViews(memory);
  view(8, 2).set([104, 105]);
  assert.equal(text(8, 2), "hi");
  assert(copy(8, 2).buffer instanceof ArrayBuffer);
  assert.throws(() => view(65536, 1), /pointer\/length/);
  memory.grow(1);
  view(65536, 1)[0] = 7;
  assert.equal(copy(65536, 1)[0], 7);
});

test("imports outside the raw ABI are refused, retained wasm-bindgen ones fail when called", () => {
  const memory = shared(), random = new Int32Array(new SharedArrayBuffer(8)), panics = [];
  const imports = (module) => threadImports(module, memory, random, { onPanic: (m) => panics.push(m), onStage() {} });
  assert.throws(() => imports(importing("env", "other")), /Unexpected prover import: env\.other/);
  assert.throws(() => imports(importing("browser", "fetch")), /browser\.fetch/);
  assert.throws(() => imports(importing("wasi", "exit")), /wasi\.exit/);
  assert.throws(() => imports(importing("env", "memory")), /env\.memory/);
  const { browser, ...rest } = imports(importing("__wbindgen_placeholder__", "x"));
  assert.throws(() => rest.__wbindgen_placeholder__.x(), /Unexpected wasm-bindgen call/);
  assert.equal(browser.random_fill(0, 65000), 0);
  assert.equal(browser.random_fill(65000, 65536), 1);
  assert.deepEqual([...random], [1, 65000]);
  browser.report_panic(0, 0);
  assert.deepEqual(panics, [""]);
});

test("running out of memory has a stable code", () => {
  assert.equal(errorCode("memory allocation of 1048576 bytes failed"), "out_of_memory");
  assert.equal(errorCode(new RangeError("WebAssembly.Instance(): Out of memory: Cannot allocate Wasm memory")), "out_of_memory");
  assert.equal(errorCode(new WebAssembly.RuntimeError("unreachable")), undefined);
});

function setup(t, react) {
  globalThis.crossOriginIsolated = true;
  t.after(() => delete globalThis.crossOriginIsolated);
  t.mock.method(globalThis, "fetch", async () => new Response(empty));
  const workers = [], events = [];
  const workerFactory = () => {
    const worker = {
      terminated: false,
      terminate() { this.terminated = true; },
      postMessage(data) { queueMicrotask(() => react(this, data, workers.indexOf(this))); },
      say(data) { this.onmessage({ data }); },
    };
    workers.push(worker);
    return worker;
  };
  const load = (options = {}, expected = identity(empty)) => loadThreadedProver("local",
    (m) => events.push(m), (s) => events.push(s), expected, { threads: 3, workerFactory, ...options });
  return { load, workers, events };
}
const start = (worker, data) => {
  if (data.role === "lead") worker.say({ kind: "started", blocks: [{}, {}] });
  else if (data.role === "pool") worker.say({ kind: "started" });
};

test("isolation and module identity are required before any thread starts", async (t) => {
  const s = setup(t, start);
  await assert.rejects(() => s.load({}, { bytes: 8, sha256: "0".repeat(64) }), /identity mismatch/);
  await assert.rejects(() => s.load({}, null), /requires a module identity/);
  globalThis.crossOriginIsolated = false;
  await assert.rejects(() => s.load(), /cross-origin isolated/);
  assert.equal(s.workers.length, 0);
});

test("calls go to the leading thread and close ends every thread", async (t) => {
  const s = setup(t, (worker, data) => {
    start(worker, data);
    if (data.method === "prove") {
      worker.say({ kind: "stage", stage: { message: "stage" } });
      worker.say({ kind: "result", value: { proof: data.pie } });
    }
  });
  const api = await s.load();
  assert.equal(s.workers.length, 3);
  assert.equal(api.identity.prover_threads, 3);
  assert.equal(api.identity.wasm_sha256, identity(empty).sha256);
  assert.deepEqual([...(await api.prove(new Uint8Array([1, 2]))).proof], [1, 2]);
  assert.deepEqual(s.events, [{ message: "stage" }]);
  api.close();
  assert(s.workers.every((worker) => worker.terminated));
});

test("a failure in any thread rejects the proof, ends all threads and keeps its code", async (t) => {
  for (const [index, message, code] of [
    [2, { kind: "error", error: "memory allocation of 8 bytes failed", code: "out_of_memory" }, "out_of_memory"],
    [0, { kind: "error", error: "RuntimeError: unreachable" }, undefined],
  ]) {
    const s = setup(t, (worker, data) => {
      start(worker, data);
      if (data.method === "prove") s.workers[index].say(message);
    });
    const api = await s.load();
    await assert.rejects(() => api.prove(new Uint8Array(1)), (error) => {
      assert.equal(error.message, message.error);
      assert.equal(error.code, code);
      return true;
    });
    assert(s.workers.every((worker) => worker.terminated));
    await assert.rejects(() => api.memory(), (error) => error.message === message.error);
  }
});

test("a Worker that cannot be created or reached rejects the load and ends the others", async (t) => {
  const s = setup(t, start);
  const make = s.workers.push.bind(s.workers);
  for (const broken of ["create", "post"]) {
    s.workers.length = 0;
    const workerFactory = () => {
      if (broken === "create" && s.workers.length === 2) throw Error("no more Workers");
      const index = s.workers.length;
      const worker = {
        terminate() { this.terminated = true; },
        postMessage(data) {
          if (broken === "post" && index === 2) throw Error("no more Workers");
          queueMicrotask(() => start({ say: (answer) => this.onmessage({ data: answer }) }, data));
        },
      };
      make(worker);
      return worker;
    };
    await assert.rejects(() => s.load({ workerFactory }), /no more Workers/);
    assert(s.workers.every((worker) => worker.terminated));
  }
});

test("a started thread that fails while another starts rejects the load", async (t) => {
  const s = setup(t, (worker, data, index) => {
    if (index < 2) start(worker, data); // The last thread never answers.
    if (index === 1) worker.say({ kind: "error", error: "left the pool" });
  });
  await assert.rejects(() => s.load(), /left the pool/);
  assert(s.workers.every((worker) => worker.terminated));
});

test("closing rejects the running call and later ones", async (t) => {
  const s = setup(t, start);
  const api = await s.load();
  const running = assert.rejects(api.prove(new Uint8Array(1)), /closed/);
  api.close();
  await running;
  await assert.rejects(() => api.memory(), /closed/);
});

test("stack use is measured and an overflow is refused", () => {
  const stack = new Uint8Array(1 << 20);
  assert.equal(stackUsed(stack), 0);
  stack[stack.length - 100] = 1;
  assert.equal(stackUsed(stack), 100);
  stack[(64 << 10) - 1] = 1;
  assert.throws(() => stackUsed(stack), /stack overflow/);
});

test("a thread that fails to start rejects the load", async (t) => {
  const s = setup(t, (worker, data) => {
    if (data.role === "pool") worker.onerror({ message: "" });
    else start(worker, data);
  });
  await assert.rejects(() => s.load(), /failed to start/);
  assert(s.workers.every((worker) => worker.terminated));
});
