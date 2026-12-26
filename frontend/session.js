export class LocalApi {
  constructor(key, scope) {
    this.key = key;
    this.scope = scope;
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
          route.startsWith("session-") ||
          ["pause", "resume", "pause-task", "resume-task", "stop"].includes(
            route,
          )
            ? AbortSignal.timeout(15000)
            : undefined,
        body:
          data instanceof File
            ? data
            : JSON.stringify(
                this.scope && data ? { ...data, scope: this.scope } : data,
              ),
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
    if (this.scope) params.set("scope", this.scope);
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
    this.interrupted = new Map();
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
    let barrier;
    // Typing never waits for a reply. Only a deliberate session switch
    // needs to wait for edits already in flight.
    this.flush = () => {
      if (barrier) throw Error("An edit is still being saved.");
      if (first || socket.readyState !== WebSocket.OPEN)
        throw Error("Reconnecting. Wait for the session to sync and retry.");
      if (this.otherDraft || this.unsynced?.prompt.length > 262144)
        throw Error("Resolve the unsaved draft before switching sessions.");
      if (!waiting.size) return;
      return new Promise((resolve, reject) => {
        const timeout = setTimeout(
          () => barrier?.("Edits not confirmed. Retry when connected."),
          5000,
        );
        barrier = (error) => {
          clearTimeout(timeout);
          barrier = null;
          if (error) reject(Error(error));
          else resolve();
        };
      });
    };
    this.send = (patch) => {
      if (first || socket.readyState !== WebSocket.OPEN) {
        if (patch.base && "base" in this.pending)
          patch.base = this.pending.base;
        Object.assign(this.pending, patch);
        return;
      }
      for (const key of Object.keys(patch)) waiting.set(key, sent + 1);
      socket.send(JSON.stringify({ ...patch, scope: this.scope }));
      sent++;
    };
    socket.onmessage = (event) => {
      if (socket !== this.socket || socket.readyState !== WebSocket.OPEN)
        return;
      this.connected = true;
      const frame = JSON.parse(event.data);
      const {
        state,
        ack,
        conflict,
        draftId,
        draftConflict,
        scope,
        session,
        error,
      } = frame;
      this.delay = 300;
      const opening = first;
      const changed = this.scope && this.scope !== scope;
      if (changed) {
        barrier?.("The session has changed.");
        if (this.unsynced || this.otherDraft) {
          const { prompt, attachments } = this.snapshot();
          this.interrupted.set(this.session, { prompt, attachments });
        }
        this.pending = {};
        waiting.clear();
        this.unsynced = this.otherDraft = null;
      }
      this.scope = scope;
      this.session = session;
      if (first) {
        first = false;
        const update = this.pending;
        this.pending = {};
        if (Object.keys(update).length) this.send(update);
      }
      for (const [key, n] of waiting) if (n <= ack) waiting.delete(key);
      this.syncDraft(
        state,
        draftId,
        !changed && (draftConflict || !!(error && this.unsynced)),
        opening,
        waiting,
      );
      const saved = this.interrupted.get(session);
      if (saved) {
        this.interrupted.delete(session);
        if (
          saved.prompt !== state.prompt ||
          JSON.stringify(saved.attachments) !==
            JSON.stringify(state.attachments)
        ) {
          this.otherDraft = {
            prompt: state.prompt,
            attachments: state.attachments,
          };
          Object.assign(state, saved, { otherDraft: this.otherDraft });
        }
      }
      for (const key of waiting.keys()) delete state[key];
      this.receive(state, conflict, frame);
      if (!waiting.size)
        barrier?.(
          error || (this.otherDraft && "Resolve the draft conflict first."),
        );
    };
    socket.onclose = (event) => {
      if (socket !== this.socket) return;
      barrier?.("Connection lost. Check your edits and retry.");
      this.connected = false;
      if (event.code === 1011)
        this.receive({}, false, { error: event.reason, disconnected: true });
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
