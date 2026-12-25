import assert from "node:assert/strict";
import { test } from "node:test";
import { inactiveReason, taskSettings } from "./settings.js";
import { profile, retryDefaults } from "./session.js";
import { numericEdit } from "./validation.js";

test("settings combinations leave the editor untouched and preserve limits and zeros", () => {
  const file = "model.gguf";
  const options = Object.freeze(
    profile({
      file,
      context: 131072,
      thinking: "off",
      budget: 4096,
      critical: 12000,
      temperature: 0,
      top_k: 0,
      top_p: 1,
      tool_limit: null,
      skills: [],
      memory: 48,
      request_attempts: null,
      compaction_retries: 0,
      lazy: true,
      mtp: true,
    }),
  );
  for (const mode of ["harness", "direct", "direct-tools"])
    for (const device of ["cpu", "amd", "nvidia"])
      for (const engine of ["local", "configured", "api"])
        for (const access of [true, false])
          for (const internet of [true, false]) {
            const local = engine === "local";
            const tools = mode !== "direct";
            const task = taskSettings({
              info: { device, presets: { example: { file } } },
              options,
              mode,
              permissions: {
                access,
                internet,
                external: engine === "configured",
              },
              externalApi: engine === "api" ? { model: "test" } : null,
              attachments: [],
              prompt: "Check",
            });
            const sent = task.settings;
            assert.equal(sent.temperature, 0);
            assert.equal(sent.top_p, 1);
            assert.equal(sent.access, tools && access);
            assert.equal(sent.internet, internet && (tools || !local));
            assert.equal(!!task.error, !internet && !local);
            assert.equal(task.active("layers"), local && device !== "cpu");
            assert.equal(
              sent.layers,
              local ? (device === "cpu" ? 0 : 999) : undefined,
            );
            assert.equal(sent.memory, local ? 46 : undefined);
            assert.equal(
              sent.budget,
              local ? 0 : engine === "api" ? undefined : 4096,
            );
            assert.equal(sent.top_k, engine === "api" ? undefined : 0);
            assert.equal(
              sent.critical,
              mode === "harness" && engine === "configured" ? 12000 : undefined,
            );
            assert.deepEqual(sent.skills, mode === "harness" ? [] : undefined);
            assert.equal(sent.request_attempts, tools ? null : undefined);
            assert.equal(sent.compaction_retries, tools ? 0 : undefined);
            assert.equal(
              sent.tool_limit,
              mode === "direct-tools" ? null : undefined,
            );
          }
  assert.equal(options.critical, 12000);
  assert.equal(options.budget, 4096);
});

test("only reset incompatible dormant limits, never reject an edit because of an invisible field", () => {
  const options = { context: 131072, budget: 8192, critical: 32000 };
  const edit = (mode, values, raw) =>
    numericEdit(
      raw,
      "context",
      ["", "", 8192],
      false,
      { ...options, ...values },
      false,
      mode,
    );
  for (const mode of ["direct", "direct-tools", "harness"]) {
    assert.deepEqual(edit(mode, { thinking: "off" }, "8192").reset, {
      budget: 0,
      critical: 0,
    });
    assert.equal(edit(mode, {}, "65536").reset, undefined);
    assert.ok(edit(mode, {}, "8192").error);
    if (mode === "harness") assert.ok(edit(mode, {}, "32768").error);
    else assert.deepEqual(edit(mode, {}, "32768").reset, { critical: 0 });
  }
});

test("strict attempts, unlimited rounds and progress checks follow the step budget", () => {
  for (const pushbacks of [0, 1, 3, null])
    for (const compromises of [0, 1, 4, null])
      for (const repairs of [1, 2, 7, null]) {
        if (pushbacks === 0 && compromises === 0) continue;
        const options = { ...retryDefaults, pushbacks, compromises, repairs };
        const strict = pushbacks ?? Infinity;
        const attempts = Math.min(
          repairs ?? Infinity,
          strict + (compromises ?? Infinity),
        );
        assert.equal(
          !!inactiveReason("compromises", options),
          strict >= (repairs ?? Infinity),
        );
        assert.equal(!!inactiveReason("repeat_limit", options), attempts === 1);
      }
});
