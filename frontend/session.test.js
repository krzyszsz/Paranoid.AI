import { test } from "node:test";
import assert from "node:assert/strict";
import { Session, profile, chooseModel, transcript } from "./session.js";
test("paging uses server byte counts and exports verbatim", async () => {
  const s = new Session("one");
  const calls = [];
  await s.read({
    request: async (path) => {
      calls.push(path);
      return calls.length === 1
        ? { text: "\u20ac", size: 3, more: true }
        : { text: "!", size: 1, more: false };
    },
  });
  assert.equal(calls[1], "events?id=one&offset=3");
  assert.deepEqual(JSON.parse(s.export()), { version: 1, text: "\u20ac!" });
});
test("reviews remain auditable even when malformed", () => {
  const text = "===== VALIDATED FEEDBACK DECISION =====\nReceipt:\n";
  assert.equal(transcript(text + "{")[0].body, "Receipt:\n{");
  const raw = '{"summary":"ok","phase":"REVIEW"}';
  const turns = transcript(text + raw);
  assert.equal(turns[0].body, "ok");
  assert.ok(turns[1].body.includes(raw) && turns[1].fold);
});
test("changing model never transfers speculative decoding or thinking to unknown weights", () => {
  const p = profile({ file: "swift", budget: 4096, mtp: true });
  const [id, next] = chooseModel({}, p, "custom");
  assert.equal(id, "");
  assert.equal(next.budget, 0);
  assert.equal(next.mtp, false);
  assert.deepEqual(chooseModel({ 48: p }, next, "swift"), ["48", p]);
});
test("small presets retain memory caps, including zero-valued overrides", () => {
  assert.equal(profile({ memory: 8 }).memory, 8);
  assert.equal(profile({ layers: 0 }).layers, 0);
});
