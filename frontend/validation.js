export function projectName(value) {
  return /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$/.test(value)
    ? { value }
    : {
        error:
          "Start with a letter or digit. Use only letters, digits, dots, dashes or underscores (80 max).",
      };
}

// Match configure() in the controller. Recheck the whole group when a
// context or budget changes, not just the field being edited.
export function budgetError({ context, budget, critical }, external) {
  if (budget > context - 2049)
    return "Thinking tokens must leave at least 2049 context tokens free.";
  if (!critical) return;
  if (!budget)
    return "Set thinking tokens above zero before using a critical budget.";
  if (critical < budget)
    return "Critical budget must be at least the normal thinking budget.";
  const output =
    !external && context >= 98304 && context < 131072
      ? 65536
      : Math.min(131072, Math.floor(context / 2));
  const max = Math.min(context - 1024, Math.max(output, budget + 1024)) - 1;
  if (critical > max)
    return `Critical budget cannot exceed ${max} with these settings.`;
}

export function numericEdit(
  raw,
  name,
  spec,
  optional,
  options,
  external,
  mode = "harness",
) {
  if (raw === "" && optional) return { value: null };
  const [, , min, max = 1000000, step = 1] = spec;
  const integer = step === 1;
  const syntax = integer ? /^\d+$/ : /^(?:\d+(?:[.,]\d{0,2})?|[.,]\d{1,2})$/;
  const value = Number(raw.replace(",", "."));
  if (
    !syntax.test(raw) ||
    !Number.isFinite(value) ||
    value < min ||
    value > max
  )
    return {
      error: `Enter a ${integer ? "whole number" : "number (up to 2 decimals)"} from ${min} to ${max}.`,
    };
  const next = { ...options, [name]: value };
  if (next.pushbacks === 0 && next.compromises === 0)
    return {
      error:
        name === "pushbacks"
          ? "Keep at least one review. To switch, allow two implementation attempts, one strict and one compromise review first."
          : "Keep at least one strict or compromise review.",
    };
  if (!["context", "budget", "critical"].includes(name)) return { value };
  // A hidden limit must never block editing a visible one. Reset only
  // incompatible dormant values, atomically with the edit, and explain why.
  const off = !external && next.thinking === "off";
  if ((off || mode !== "harness") && budgetError(next, external)) {
    const reset = { critical: 0 };
    if (off && next.budget > next.context - 2049) reset.budget = 0;
    if (!budgetError({ ...next, ...reset }, external))
      return {
        value,
        reset,
        notice: "Inactive thinking limits no longer fit. Reset to automatic.",
      };
  }
  return { value, error: budgetError(next, external) };
}
