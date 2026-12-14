import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { getStarkKey } from "@scure/starknet";
import { testWallet } from "../scripts/live-wallet-adapter.mjs";
import {
  CHAIN,
  depositCalls,
  hex,
  newRound,
  selector,
} from "../web/live-core.mjs";

const SEND = "starknet_addInvokeTransaction";
const STATUS = "starknet_getTransactionStatus";
const limited = () => new Response(null, { status: 429 });
const missing = () =>
  Response.json({ error: { code: 29, message: "Transaction hash not found" } });
const found = () => Response.json({ result: { finality_status: "RECEIVED" } });
const accepted = (intent) =>
  Response.json({ result: { transaction_hash: intent.hash } });

async function setup(t, steps) {
  const dir = await mkdtemp(join(tmpdir(), "live-wallet-test-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const credentials = {
    STARKNET_ACCOUNT_ADDRESS: "0x123",
    STARKNET_PRIVATE_KEY: "0x1",
  };
  for (const [name, value] of Object.entries(credentials)) {
    const previous = process.env[name];
    t.after(() => {
      if (previous === undefined) delete process.env[name];
      else process.env[name] = previous;
    });
    process.env[name] = value;
  }
  const prices = { price_in_fri: "0x1" };
  const config = { bank: "0x456" };
  const round = newRound(
    credentials.STARKNET_ACCOUNT_ADDRESS,
    config.bank,
    0,
    "0.001",
  );
  let step = 0;
  let intent;
  t.mock.method(globalThis, "fetch", async (_, options) => {
    const { method, params } = JSON.parse(options.body);
    switch (method) {
      case "starknet_chainId":
        return Response.json({ result: CHAIN });
      case "starknet_call":
        return Response.json({
          result:
            params.request.entry_point_selector === selector("get_public_key")
              ? [hex(getStarkKey(credentials.STARKNET_PRIVATE_KEY))]
              : Array(9).fill("0x0"),
        });
      case "starknet_getBlockWithTxHashes":
        return Response.json({
          result: {
            l1_gas_price: prices,
            l2_gas_price: prices,
            l1_data_gas_price: prices,
          },
        });
      case "starknet_getNonce":
        return Response.json({ result: "0x7" });
      case SEND:
      case STATUS: {
        assert.ok(
          step < steps.length,
          "Unexpected extra submission or status check",
        );
        const [expected, reply] = steps[step++];
        assert.equal(method, expected);
        const saved = JSON.parse(
          await readFile(join(dir, "intent-0.json"), "utf8"),
        );
        intent ??= saved;
        assert.deepEqual(saved, intent);
        if (method === SEND)
          assert.deepEqual(params.invoke_transaction, intent.payload);
        else assert.equal(params.transaction_hash, intent.hash);
        return reply(intent);
      }
      default:
        assert.fail("Unexpected RPC: " + method);
    }
  });
  const delays = [];
  const wallet = await testWallet(config, dir, {
    sleep: async (ms) => delays.push(ms),
  });
  return {
    submit: () =>
      wallet.request(
        {
          type: "wallet_addInvokeTransaction",
          params: { invoke_transaction: depositCalls(round) },
        },
        round,
      ),
    async verify(expectedDelays) {
      assert.equal(step, steps.length);
      assert.deepEqual(delays, expectedDelays);
      assert.deepEqual(await readdir(dir), ["intent-0.json"]);
      return intent.hash;
    },
  };
}

test("a rate-limited deposit already known by hash resumes without a second send", async (t) => {
  const run = await setup(t, [
    [SEND, limited],
    [STATUS, found],
  ]);
  const result = await run.submit();
  assert.equal(result.transaction_hash, await run.verify([1000]));
});

test("a missing deposit is resent using the original signed payload", async (t) => {
  const run = await setup(t, [
    [SEND, limited],
    [STATUS, missing],
    [SEND, accepted],
  ]);
  const result = await run.submit();
  assert.equal(result.transaction_hash, await run.verify([1000]));
});

test("a lost response to the resend is recovered by checking the same hash again", async (t) => {
  const run = await setup(t, [
    [SEND, limited],
    [STATUS, missing],
    [SEND, limited],
    [STATUS, found],
  ]);
  const result = await run.submit();
  assert.equal(result.transaction_hash, await run.verify([1000, 2000]));
});

test("an unresolved deposit stops after bounded checks and reports its hash", async (t) => {
  const run = await setup(t, [
    [SEND, limited],
    [STATUS, limited],
    [STATUS, missing],
    [SEND, limited],
    [STATUS, missing],
  ]);
  let reportedHash;
  await assert.rejects(run.submit(), (error) => {
    const match =
      /Deposit submission unresolved after HTTP 429\. Check saved transaction (0x[0-9a-f]+):/.exec(
        error.message,
      );
    assert.ok(match, error.message);
    reportedHash = match[1];
    return true;
  });
  assert.equal(reportedHash, await run.verify([1000, 2000, 4000]));
});
