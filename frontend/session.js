import { projectName } from "./validation.js";

export class LocalApi {
  constructor(key) {
    this.key = key;
  }
  async request(route, data) {
    let response;
    try {
      response = await fetch("/" + route, {
        headers: { "X-Session": this.key },
        method: data ? "POST" : "GET",
        // A dead connection must not hold the polling loop forever.
        signal:
          !data ||
          ["pause", "resume", "pause-task", "resume-task", "stop"].includes(
            route,
          )
            ? AbortSignal.timeout(15000)
            : undefined,
        body: data instanceof File ? data : JSON.stringify(data),
      });
    } catch {
      throw Error(
        "Cannot reach Paranoid.AI. Check Docker Compose. Reconnecting automatically.",
      );
    }
    let result;
    try {
      result = await response.json();
    } catch {
      throw Error(
        "The controller returned an unreadable response. Check Docker and retry.",
      );
    }
    if (!response.ok) throw Error(result.error || response.status);
    return result;
  }
  async upload(file, project) {
    const params = new URLSearchParams({
      file: project ? "image." + file.type.split("/")[1] : file.name,
    });
    if (project) params.set("project", project);
    return (await this.request("upload?" + params, file)).file;
  }
}

// Reconnect without replaying old commands. Only editable fields are synced;
// accepted tasks and their transcripts always come from the controller.
export class WorkspaceLink {
  constructor(key, snapshot, receive) {
    this.key = key;
    this.snapshot = snapshot;
    this.receive = receive;
    this.pending = {};
    this.delay = 300;
    this.writer = crypto.getRandomValues(new Uint32Array(4)).join("-") + ":";
    this.sequence = 0;
    this.draftId = "";
  }
  // Chain edits locally, without waiting for a round trip per keystroke.
  // Only the latest snapshot needs to survive a broken connection.
  writeDraft({ prompt, attachments }) {
    if (this.otherDraft) return;
    const draftBase = this.unsynced?.draftId ?? this.draftId;
    if (prompt.length > 262144) {
      this.unsynced = { prompt, attachments, draftId: draftBase };
      return;
    }
    const draftId = this.writer + ++this.sequence;
    this.unsynced = { prompt, attachments, draftId };
    if (this.connected && this.socket.readyState === WebSocket.OPEN)
      this.send({ ...this.unsynced, draftBase });
  }
  resolveDraft = (keepMine) => {
    const other = this.otherDraft;
    if (!other) return;
    this.otherDraft = null;
    this.receive({ ...(keepMine ? {} : other), otherDraft: null });
    if (keepMine) this.writeDraft(this.snapshot());
  };
  syncDraft(state, draftId, rejected, first, waiting) {
    const local = this.unsynced;
    // The last edit depends on every preceding one. If a link in the chain
    // was stale, the last edit will be rejected too. Ignore earlier replies
    // so one burst cannot reopen a conflict after the user has resolved it.
    if (waiting.has("prompt")) return;
    // A disconnect can lose the ACK for any prefix of our own edits. Never
    // replay them over a draft written by a different tab in the meantime.
    if (first && local && !this.otherDraft) {
      if (draftId === local.draftId && local.prompt === state.prompt)
        this.unsynced = null;
      else if (draftId === this.draftId || draftId.startsWith(this.writer)) {
        if (local.prompt.length <= 262144)
          this.send({ ...local, draftBase: draftId });
      } else rejected = true;
    }
    if (rejected || this.otherDraft) {
      this.draftId = draftId;
      this.unsynced = null;
      state.otherDraft = this.otherDraft = {
        prompt: state.prompt,
        attachments: state.attachments,
      };
    }
    if (
      this.otherDraft ||
      waiting.has("prompt") ||
      this.unsynced?.prompt.length > 262144
    ) {
      delete state.prompt;
      delete state.attachments;
    } else {
      this.draftId = draftId;
      this.unsynced = null;
    }
  }
  connect = () => {
    if (!this.key || !/^[a-zA-Z0-9_-]+$/.test(this.key)) return;
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = (this.socket = new WebSocket(
      protocol + "//" + location.host + "/sync",
      ["paranoid", this.key],
    ));
    let sent = 0,
      first = true;
    const waiting = new Map();
    this.send = (patch) => {
      if (first || socket.readyState !== WebSocket.OPEN) {
        if (patch.base && "base" in this.pending)
          patch.base = this.pending.base;
        Object.assign(this.pending, patch);
        return;
      }
      for (const key of Object.keys(patch)) waiting.set(key, sent + 1);
      socket.send(JSON.stringify(patch));
      sent++;
    };
    socket.onmessage = (event) => {
      if (socket !== this.socket || socket.readyState !== WebSocket.OPEN)
        return;
      this.connected = true;
      const { state, ack, conflict, draftId, draftConflict } = JSON.parse(
        event.data,
      );
      this.delay = 300;
      const opening = first;
      if (first) {
        first = false;
        const initial = this.snapshot();
        const missing = Object.fromEntries(
          Object.entries(initial).filter(([key]) => !(key in state)),
        );
        const update = { ...missing, ...this.pending };
        // An initial snapshot only seeds an empty workspace. A simultaneous
        // connection may already have selected a preset by the time it lands.
        if (update.options && !("base" in update)) update.base = {};
        this.pending = {};
        if (Object.keys(update).length) this.send(update);
      }
      for (const [key, n] of waiting) if (n <= ack) waiting.delete(key);
      this.syncDraft(state, draftId, draftConflict, opening, waiting);
      for (const key of waiting.keys()) delete state[key];
      this.receive(state, conflict);
    };
    socket.onclose = () => {
      if (socket !== this.socket) return;
      this.connected = false;
      this.retry = setTimeout(this.connect, this.delay);
      this.delay = Math.min(5000, 2 * this.delay);
    };
  };
  close = () => {
    this.connected = false;
    clearTimeout(this.retry);
    const socket = this.socket;
    this.socket = null;
    socket?.close();
  };
}

// Byte offsets belong to one session. A slow page must not append to a newly selected run.
export class Session {
  constructor(id = "") {
    this.id = id;
    this.offset = 0;
    this.text = "";
    this.more = false;
    this.complete = false;
  }
  async read(api) {
    if (!this.id) return;
    do {
      const event = await api.request(
        "events?id=" + encodeURIComponent(this.id) + "&offset=" + this.offset,
      );
      this.offset += event.size;
      this.resumable = !!event.resumable;
      // A damaged optional sidecar must not prevent reading a saved conversation.
      if (
        typeof event.stats?.model === "string" &&
        Number.isInteger(event.stats.calls)
      )
        this.stats = event.stats;
      this.text += event.text;
      this.more = event.more && event.size > 0;
    } while (this.more);
  }
  export() {
    return JSON.stringify({ version: 1, text: this.text });
  }
}

export const modelCard = (info, file) =>
  Object.values(info.presets).find((p) => p.file === file);

// Keep only navigation and access choices in this tab. Named presets and
// transcripts are authoritative on the server and may have been removed.
export function restoreWorkspace(info, saved) {
  const profiles = { ...info.presets, ...info.custom };
  let preset =
    typeof saved?.preset === "string" && Object.hasOwn(profiles, saved.preset)
      ? saved.preset
      : Object.hasOwn(profiles, info.default)
        ? info.default
        : Object.keys(info.presets)[0];
  let selected = profile(profiles[preset]);
  const choice = saved?.file ?? info.initial_file;
  if (!saved?.preset && info.models.includes(choice))
    [preset, selected] = chooseModel(profiles, selected, choice);
  const isolated = modelCard(info, selected.file)?.isolated;
  return {
    preset,
    options: selected,
    mode:
      typeof saved?.mode === "string" && Object.hasOwn(modeLabels, saved.mode)
        ? saved.mode
        : "harness",
    project:
      typeof saved?.project === "string" && !projectName(saved.project).error
        ? saved.project
        : "sandbox",
    permissions: {
      access: !isolated && saved?.access !== false,
      internet: !isolated && saved?.internet !== false,
      external: false,
    },
    session: new Session(
      info.active ||
        (info.history.includes(saved?.history)
          ? saved.history
          : saved
            ? ""
            : info.download_issue?.id),
    ),
  };
}

export function rememberWorkspace({
  preset,
  mode,
  project,
  options,
  permissions,
  session,
}) {
  return JSON.stringify({
    preset,
    mode,
    project,
    file: options.file,
    access: permissions.access,
    internet: permissions.internet,
    history: session.id,
  });
}

export function transcript(text) {
  const parts = text.split(/(^===== .*? =====$)/gm);
  const turns = [];
  if (parts[0].trim())
    turns.push({ title: "Activity", body: parts[0], fold: false });
  for (let i = 1; i < parts.length; i += 2) {
    const title = parts[i].slice(6, -6),
      body = parts[i + 1].replace(/^\r?\n|\r?\n$/g, "");
    if (title === "END TURN" || title === "Finished" || title === "Partial") {
      if (body.trim()) turns.push({ title: "Activity", body, fold: true });
      continue;
    }
    if (
      title === "VALIDATED FEEDBACK DECISION" ||
      title === "HARNESS EFFECTIVE REVIEW"
    ) {
      try {
        const record = JSON.parse(body.slice(body.indexOf("{")));
        if (record.phase && typeof record.summary === "string")
          turns.push({
            title:
              String(record.phase).replaceAll("_", " ") +
              " · " +
              (record.status || record.decision || ""),
            body: record.summary,
            markdown: true,
          });
      } catch {
        /* A receipt can span pages. Keep the raw text as well. */
      }
    }
    turns.push({
      title,
      body,
      markdown: [
        "You",
        "Assistant",
        "ASSISTANT",
        "Earlier user",
        "Earlier assistant",
      ].includes(title),
      fold: /reason|thinking|system|usage|context|REQUEST|RESPONSE|VALIDATED|EFFECTIVE|^USER$|^Terminal output \(exit 0\)$/i.test(
        title,
      ),
    });
  }
  return turns;
}

export const modeLabels = {
  direct: "Direct",
  "direct-tools": "Direct + tools",
  harness: "Harness",
};

export const retryDefaults = {
  retries: 1,
  analysis_attempts: 2,
  requirements_attempts: 2,
  plan_attempts: 2,
  repairs: 7,
  pushbacks: 3,
  compromises: 4,
  final_reviews: 1,
  repeat_limit: 2,
  request_attempts: 2,
  compaction_retries: 1,
};

// Engine metadata comes from the built-in card, never the editable tab state.
export function profile({
  thinking_levels,
  default_thinking,
  description,
  draft_file,
  projector,
  image_context,
  placement,
  tensor_override,
  drafts,
  min_p,
  ...settings
}) {
  return {
    ...(thinking_levels && { thinking: default_thinking ?? "high" }),
    top_k: 20,
    top_p: 0.95,
    ...retryDefaults,
    tool_limit: 12,
    critical: 0,
    layers: 999,
    lazy: false,
    ...settings,
    // This is the server cap, not the machine's advertised memory tier.
    memory: Math.min(settings.memory ?? 46, 46),
  };
}
export const modelName = (file) =>
  file?.replace(/-00001-of-\d{5}/, "").replace(/\.gguf$/, "") || "";

export const modelLabel = (info, file) =>
  modelCard(info, file)?.label || modelName(file);

// The editor describes the next task, never the running server.
export function modelChoice(info, options, externalApi, permissions) {
  if (externalApi || permissions.external)
    return {
      external: true,
      name: externalApi
        ? externalApi.model || "External API"
        : "Server endpoint",
      status: "External",
    };
  const { file } = options;
  const installed = info.models.includes(file);
  const available =
    installed ||
    modelCard(info, file) ||
    Object.values(info.custom).some(
      (p) =>
        p.file === file &&
        p.repo &&
        p.repo === options.repo &&
        (p.folder || "") === (options.folder || ""),
    );
  return {
    name: modelLabel(info, file),
    installed,
    needsInstall: !available,
    status:
      info.transfer?.model === file
        ? info.transfer.paused
          ? "Download paused"
          : "Installing"
        : installed
          ? "Loads on send"
          : !available
            ? "Install first"
            : info.unfinished.includes(file)
              ? "Resumes on send"
              : "Downloads on send",
  };
}

export function activity(info) {
  const { active, transfer, stats, status, model_phase: phase } = info;
  if (!active) return info.uploading ? { phase: "Uploading" } : null;
  const file = transfer?.model || stats?.model;
  const remote = stats?.engine === "External";
  const name = remote ? file : modelLabel(info, file);
  if (status === "Stopping") return { phase: "Stopping", name, file };
  if (transfer)
    return { phase: transfer.paused ? "Paused" : transfer.phase, name, file };
  if (phase === "unloading") return { phase: "Unloading", name, file };
  if (info.can_pause && (status === "Paused" || status === "Pausing"))
    return { phase: status, name, file, step: remote ? "External" : "Loaded" };
  if (phase === "loading") return { phase: "Loading", name, file };
  if (phase === "unknown") return { phase: "Checking cleanup", name, file };
  if (!remote && phase !== "loaded") return { phase: "Preparing", name, file };
  const step = stats?.live
    ? stats.live.generated
      ? "Generating"
      : "Reading prompt"
    : stats?.calls
      ? "Working"
      : "";
  return { phase: remote ? "External" : "Loaded", name, file, step };
}

export function chooseModel(profiles, current, file) {
  const matches = Object.entries(profiles).filter(([, p]) => p.file === file);
  // One GGUF can be shared by several GPU budgets.
  const selected =
    matches.find(([, p]) => p.vram === current.vram) ?? matches[0];
  if (selected) return [selected[0], profile(selected[1])];
  const { vram, dflash, thinking, ...shared } = current;
  return [
    "",
    {
      ...shared,
      file,
      repo: "",
      folder: "",
      mtp: false,
      lazy: false,
      isolated: false,
      budget: 0,
      critical: 0,
    },
  ];
}
