import { modelCard, retryDefaults } from "./session.js";
import { budgetError } from "./validation.js";

export const toolRetries = ["request_attempts", "compaction_retries"];

// The shared editor keeps the whole profile. Only settings that apply to
// this turn belong in the request; switching modes must not edit a preset.
export function taskSettings({
  info,
  mode,
  options,
  permissions,
  externalApi,
  prompt,
  attachments,
}) {
  const external = !!externalApi || permissions.external;
  const card = external ? null : modelCard(info, options.file);
  const harness = mode === "harness";
  const tools = mode !== "direct";
  const files = attachments.filter((name) =>
    prompt.includes("/project/" + name),
  );
  const images = external || !!card;
  const network =
    tools || external || (images && permissions.access && files.length > 0);
  const context =
    files.length && card?.image_context
      ? Math.min(options.context, card.image_context)
      : options.context;
  const thinkingOff = !external && options.thinking === "off";
  const keys = new Set([
    "temperature",
    "top_p",
    "context",
    "deadline_minutes",
    "request_minutes",
  ]);
  if (harness) {
    keys.add("skills");
    for (const key of Object.keys(retryDefaults)) keys.add(key);
  } else if (tools) {
    keys.add("tool_limit");
    for (const key of toolRetries) keys.add(key);
  }
  if (!externalApi) {
    keys.add("budget");
    keys.add("top_k");
    if (harness) keys.add("critical");
  }
  if (!external) {
    for (const key of [
      "file",
      "repo",
      "folder",
      "vram",
      "mtp",
      "dflash",
      "lazy",
      "thinking",
      "memory",
      "batch",
      "cache",
    ])
      keys.add(key);
    if (info.device !== "cpu") keys.add("layers");
  }
  const settings = {
    ...Object.fromEntries([...keys].map((key) => [key, options[key]])),
    mode,
    external,
    internet: network && permissions.internet,
    access: (tools || (images && files.length > 0)) && permissions.access,
    attachments: files,
    context,
  };
  if (externalApi) settings.external_api = externalApi;
  if (thinkingOff) {
    settings.budget = 0;
    delete settings.critical;
  }
  if (!external && info.device === "cpu") settings.layers = 0;
  let error = budgetError(settings, external);
  if (error && context < options.context)
    error =
      "Image context: " + context.toLocaleString("en-US") + " tokens. " + error;
  if (files.length && !settings.access)
    error = "Enable project access or remove the image reference.";
  if (files.length && !images)
    error =
      "This model has no vision adapter. Choose a vision preset or remove the image.";
  if (external && !settings.internet)
    error = "Enable Internet under Permissions to use external inference.";
  return {
    settings,
    active: (key) => keys.has(key),
    card,
    network,
    tools,
    images,
    error,
  };
}

export function inactiveReason(name, options, external) {
  if (name === "budget" || name === "critical") {
    if (!external && options.thinking === "off")
      return "Thinking is off. Turn it on to use this limit.";
    if (name === "critical" && !options.budget)
      return "Set Thinking tokens above zero to enable a separate review budget.";
  }
  const { repairs, pushbacks, compromises } = options;
  if (
    name === "compromises" &&
    (pushbacks === null || (repairs !== null && pushbacks >= repairs))
  )
    return "Strict reviews cover every attempt. Set fewer strict reviews than implementation attempts to allow compromise.";
  if (
    name === "repeat_limit" &&
    (repairs === 1 ||
      (pushbacks !== null &&
        compromises !== null &&
        pushbacks + compromises === 1))
  )
    return "Only one attempt is possible. Allow more attempts and reviews to check for repetition.";
}
