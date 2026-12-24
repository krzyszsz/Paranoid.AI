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

export function numericEdit(raw, name, spec, optional, options, external) {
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
    return { error: "Keep at least one strict or compromise review." };
  return { value, error: budgetError(next, external) };
}
