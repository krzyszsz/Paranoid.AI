import { test } from "node:test";
import assert from "node:assert/strict";
import { budgetError, numericEdit, projectName } from "./validation.js";

test("only a deliberate blank removes a limit", () => {
  const read = (raw, optional = true) =>
    numericEdit(raw, "retries", ["", "", 1], optional, {}, false);
  assert.equal(read("").value, null);
  assert.ok(read("", false).error);
  for (const raw of [
    "0",
    "-0",
    "1e",
    "1e2",
    "  ",
    "1.0",
    "10px",
    "NaN",
    "0xFF",
    "1000001",
  ])
    assert.ok(read(raw).error, raw);
  assert.equal(read("1000000").value, 1000000);
  assert.equal(read("001").value, 1);
});

test("decimal controls accept either separator without rounding invalid input", () => {
  const read = (raw) =>
    numericEdit(raw, "temperature", ["", "", 0, 2, 0.01], false, {});
  for (const raw of ["0.25", "0,25", ".25"])
    assert.equal(read(raw).value, 0.25);
  for (const raw of ["0.001", "2.01", "1,1.1", ".", "-0.1", ""])
    assert.ok(read(raw).error, raw);
  assert.equal(read("0").value, 0);
  assert.equal(read("2.00").value, 2);
});

test("budget thresholds preserve space for input and output, including remote engines", () => {
  for (const [context, budget, max, external] of [
    [8192, 6143, 7166, false],
    [98304, 4096, 65535, false],
    [98304, 4096, 49151, true],
    [1048576, 4096, 131071, false],
  ]) {
    assert.equal(
      budgetError({ context, budget, critical: max }, external),
      undefined,
    );
    assert.ok(budgetError({ context, budget, critical: max + 1 }, external));
    assert.ok(budgetError({ context, budget, critical: budget - 1 }, external));
    assert.ok(
      budgetError({ context, budget: context - 2048, critical: 0 }, external),
    );
  }
});

test("project input and tab restoration accept the same complete names", () => {
  for (const name of ["one", "a.b-2_x", "z".repeat(80)])
    assert.equal(projectName(name).value, name);
  for (const name of ["", "../x", ".x", "a/b", "z".repeat(81)])
    assert.ok(projectName(name).error);
});
