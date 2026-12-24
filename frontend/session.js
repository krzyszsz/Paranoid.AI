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
      // Keep the draft available in the editing tab if it exceeds the sync
      // budget. Never retry an oversized frame on every reconnect.
      if (patch.prompt?.length > 262144) patch = { ...patch, prompt: "" };
      if (first || socket.readyState !== WebSocket.OPEN) {
        Object.assign(this.pending, patch);
        return;
      }
      for (const key of Object.keys(patch)) waiting.set(key, sent + 1);
      socket.send(JSON.stringify(patch));
      sent++;
    };
    socket.onmessage = (event) => {
      if (socket !== this.socket) return;
      this.connected = true;
      const { state, ack } = JSON.parse(event.data);
      this.delay = 300;
      if (first) {
        first = false;
        const initial = this.snapshot();
        const missing = Object.fromEntries(
          Object.entries(initial).filter(([key]) => !(key in state)),
        );
        const update = { ...missing, ...this.pending };
        this.pending = {};
        if (Object.keys(update).length) this.send(update);
      }
      for (const [key, n] of waiting) {
        if (n > ack) delete state[key];
        else waiting.delete(key);
      }
      this.receive(state);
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
    mode: saved?.mode === "direct" ? "direct" : "harness",
    project:
      typeof saved?.project === "string" &&
      /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$/.test(saved.project)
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
      fold: /reason|thinking|system|usage|context|REQUEST|RESPONSE|VALIDATED|EFFECTIVE|^USER$/i.test(
        title,
      ),
    });
  }
  return turns;
}

// Engine metadata comes from the built-in card, never the editable tab state.
export function profile({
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
    memory: 48,
    top_k: 20,
    top_p: 0.95,
    analysis_attempts: 2,
    requirements_attempts: 2,
    plan_attempts: 2,
    request_attempts: 2,
    compaction_retries: 1,
    repeat_limit: 2,
    retries: 1,
    critical: 0,
    layers: 999,
    lazy: false,
    repairs: 7,
    pushbacks: 3,
    compromises: 4,
    final_reviews: 1,
    ...settings,
  };
}
export const modelName = (file) =>
  file?.replace(/-00001-of-\d{5}/, "").replace(/\.gguf$/, "") || "";
export function chooseModel(profiles, current, file) {
  const matches = Object.entries(profiles).filter(([, p]) => p.file === file);
  // One GGUF can be shared by several GPU budgets.
  const selected =
    matches.find(([, p]) => p.vram === current.vram) ?? matches[0];
  if (selected) return [selected[0], profile(selected[1])];
  const { vram, dflash, ...shared } = current;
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
