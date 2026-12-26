import { test } from "node:test";
import assert from "node:assert/strict";
import {
  Session,
  activity,
  modelChoice,
  profile,
  chooseModel,
  transcript,
  LocalApi,
  modelCard,
} from "./session.js";

test("installed files never imply loaded models; the live model belongs to the task", () => {
  const info = {
    presets: { local: { file: "a.gguf", label: "First" } },
    unfinished: [],
    models: ["b.gguf"],
    custom: {},
  };
  assert.equal(activity(info), null);
  const selected = (file) => modelChoice(info, { file }, null, {});
  assert.equal(selected("a.gguf").status, "Downloads on send");
  assert.equal(selected("b.gguf").status, "Loads on send");
  assert.ok(selected("custom.gguf").needsInstall);
  info.unfinished.push("a.gguf");
  assert.equal(selected("a.gguf").status, "Resumes on send");
  info.active = "running";
  info.stats = { model: "a.gguf", live: { generated: 9 } };
  for (const phase of ["loading", "loaded", "unloading"]) {
    const operation = activity({ ...info, model_phase: phase });
    assert.equal(operation.name, "First");
    assert.equal(operation.phase.toLowerCase(), phase);
    assert.equal(operation.step, phase === "loaded" ? "Generating" : undefined);
  }
  info.stats = { engine: "External", model: "team/remote" };
  assert.equal(activity(info).name, "team/remote");
  assert.equal(activity(info).phase, "External");
  assert.equal(
    modelChoice(info, {}, null, { external: true }).name,
    "Server endpoint",
  );
  assert.equal(activity({ ...info, status: "Stopping" }).phase, "Stopping");
});
test("shared weights preserve the chosen VRAM tier and never leak placement into custom models", () => {
  const presets = {
    8: { file: "shared", vram: 8 },
    16: { file: "shared", vram: 16 },
  };
  assert.equal(chooseModel(presets, presets[16], "shared")[0], "16");
  const [, custom] = chooseModel(
    presets,
    { ...presets[16], dflash: true, thinking: "xhigh" },
    "custom",
  );
  assert.equal(custom.vram, undefined);
  assert.equal(custom.dflash, undefined);
  assert.equal(custom.thinking, undefined);
  assert.equal(custom.mtp, false);
});
test("renamed presets use the original model safety and never broadcast engine internals", () => {
  const builtIn = {
    file: "replacement.gguf",
    isolated: true,
    description: "Sensitive",
    thinking_levels: { xhigh: "xhigh", low: "low" },
    default_thinking: "xhigh",
    placement: { cpu_moe: 2 },
    tensor_override: "example=CPU",
    drafts: 9,
    draft_file: "draft.gguf",
    image_context: 4096,
    projector: "other.gguf",
  };
  const info = {
    presets: { Example: builtIn },
    custom: { mine: { file: builtIn.file } },
  };
  assert.equal(modelCard(info, info.custom.mine.file).isolated, true);
  const settings = profile(builtIn);
  assert.equal(settings.thinking, "xhigh");
  assert.equal(profile({ ...builtIn, thinking: "low" }).thinking, "low");
  for (const key of [
    "thinking_levels",
    "default_thinking",
    "placement",
    "description",
    "image_context",
    "tensor_override",
    "draft_file",
    "drafts",
    "projector",
  ])
    assert.equal(key in settings, false);
});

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
test("a failed page retries from its last successful byte without duplicating previous text", async () => {
  const s = new Session("large");
  const calls = [];
  const api = {
    request: async (path) => {
      calls.push(path);
      if (calls.length === 1) return { text: "abc", size: 3, more: true };
      if (calls.length === 2) throw Error("interrupted");
      return {
        text: "end",
        size: 3,
        more: false,
        stats: { model: "local", calls: 2 },
      };
    },
  };
  await assert.rejects(s.read(api), /interrupted/);
  await s.read(api);
  assert.deepEqual(calls, [
    "events?id=large&offset=0",
    "events?id=large&offset=3",
    "events?id=large&offset=3",
  ]);
  assert.equal(s.text, "abcend");
  assert.equal(s.stats.calls, 2);
  assert.deepEqual(JSON.parse(s.export()), { version: 1, text: s.text });
});
test("reviews remain auditable even when malformed", () => {
  const text = "===== VALIDATED FEEDBACK DECISION =====\nReceipt:\n";
  assert.equal(transcript(text + "{")[0].body, "Receipt:\n{");
  const raw = '{"summary":"ok","phase":"REVIEW"}';
  const turns = transcript(text + raw);
  assert.equal(turns[0].body, "ok");
  assert.ok(turns[1].body.includes(raw) && turns[1].fold);
});
test("tool commands and failures are visible but successful output is expandable", () => {
  const turns = transcript(
    "===== Terminal command =====\n$ cat report\n===== Terminal output (exit 0) =====\nstdout | ok\n" +
      "===== Terminal output (exit 1) =====\nstderr | failed\n===== Assistant =====\nPartial result",
  );
  assert.deepEqual(
    turns.map((turn) => turn.fold),
    [false, true, false, false],
  );
  assert.equal(turns[1].markdown, false);
  assert.equal(turns[3].markdown, true);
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

test("scoped actions carry the original session, not a later selection", async (t) => {
  const sent = [];
  t.mock.method(globalThis, "fetch", async (path, init) => {
    sent.push([path, init]);
    return { ok: true, json: async () => ({ file: "image.png" }) };
  });
  const tab = new LocalApi("private", "first");
  await tab.request("preset", { name: "original" });
  await tab.upload(
    new File(["img"], "a.png", { type: "image/png" }),
    "project",
  );
  await new LocalApi("private").request("session-open", { scope: "second" });
  assert.equal(JSON.parse(sent[0][1].body).scope, "first");
  assert.equal(
    new URL(sent[1][0], "http://local").searchParams.get("scope"),
    "first",
  );
  assert.equal(JSON.parse(sent[2][1].body).scope, "second");
});
