const $ = (id) => document.getElementById(id);
const key = location.hash.slice(1) || sessionStorage.key;
sessionStorage.key = key;
history.replaceState(null, "", location.pathname);
async function api(path, data) {
  const res = await fetch("/" + path, {
    method: data ? "POST" : "GET",
    headers: { "X-Session": key },
    body: data instanceof File ? data : JSON.stringify(data),
  });
  const result = await res.json();
  if (!res.ok) throw Error(result.error || res.status);
  return result;
}
function error(e) {
  $($("models").open ? "notice" : "error").textContent = e.message;
}
function bind(id, fn, type = "click") {
  $(id).addEventListener(type, async (e) => {
    try {
      $("error").textContent = "";
      await fn(e);
    } catch (e) {
      error(e);
    }
  });
}
function options(id, list, selected) {
  $(id).replaceChildren(...list.map(([k, v]) => new Option(v, k)));
  if (list.some(([k]) => k === selected)) $(id).value = selected;
}
const fields = {
  context: ["Context tokens", "Maximum input and output combined."],
  temperature: ["Temperature", "Lower values reduce variation."],
  budget: [
    "Thinking tokens",
    "Zero for non-reasoning models. Critical reviews can use up to four times this.",
  ],
  top_k: ["Top K", "Candidate count per token."],
  top_p: ["Top P", "Cumulative probability threshold."],
  cache: [
    "Prompt cache (MiB)",
    "RAM available for returning to previous prompts.",
  ],
  layers: [
    "GPU layers",
    "999 offloads all eligible layers. Reduce to trade GPU memory for CPU work.",
  ],
  critical: [
    "Critical thinking tokens",
    "Zero uses four times the regular budget, bounded by the output limit.",
  ],
  repairs: [
    "Implementation attempts",
    "Maximum attempts per step, including the first.",
  ],
  pushbacks: ["Strict reviews", "Reviews before considering compromise."],
  compromises: [
    "Compromise reviews",
    "Additional reviews that can accept a documented limitation.",
  ],
  final_reviews: [
    "Final reviews",
    "How many times to review the complete result.",
  ],
  batch: ["Microbatch", "Tokens processed together during prompt evaluation."],
  retries: [
    "Alternative approaches",
    "How many additional plans may be tried.",
  ],
};
for (const [id, [label, hint]] of Object.entries(fields)) {
  const el = document.createElement("label");
  el.textContent = label;
  const input = document.createElement("input");
  input.id = id;
  input.type = "number";
  input.step = "any";
  input.title = hint;
  const tip = document.createElement("button");
  tip.title = hint;
  tip.textContent = "i";
  el.append(tip, input);
  $("numbers").append(el);
}
document.querySelectorAll("button[title]").forEach((btn) => {
  btn.setAttribute("aria-label", btn.title);
  if (btn.textContent.trim() === "i")
    btn.onclick = (e) => {
      e.preventDefault();
      alert(btn.title);
    };
});
class Settings {
  apply() {
    const p = {
      top_k: 20,
      top_p: 0.95,
      retries: 1,
      critical: 0,
      layers: 999,
      repairs: 7,
      pushbacks: 3,
      compromises: 4,
      final_reviews: 1,
      ...this.profiles[$("preset").value],
    };
    for (const k of Object.keys(fields)) $(k).value = p[k];
    $("mtp").checked = p.mtp;
    $("repo").value = p.repo || "";
    $("remote").value = (p.folder || "") + p.file;
    this.models(p.file);
  }
  models(file) {
    const list = [...new Set([file, ...this.state.models])].map((k) => [
      k,
      k.replace(/-00001-of-\d{5}/, "").replace(".gguf", "") +
        (this.state.models.includes(k) ? "" : " (not installed)"),
    ]);
    options("file", list, file);
  }
  read() {
    const p = { file: $("file").value, mtp: $("mtp").checked };
    for (const k of Object.keys(fields)) p[k] = Number($(k).value);
    return p;
  }
  refresh(info) {
    this.state = info;
    this.profiles = { ...info.presets, ...info.custom };
    options(
      "preset",
      Object.keys(this.profiles).map((k) => [
        k,
        info.presets[k] && k !== "Original"
          ? k +
            " GB · " +
            (k === "48" ? "Swift QUASAR" : info.presets[k].repo.split("-")[2])
          : k,
      ]),
      $("preset").value || info.default,
    );
    if (!$("file").value) this.apply();
    else this.models($("file").value);
    $("projects").replaceChildren(
      ...info.projects.map((k) => new Option(k, k)),
    );
    $("externalRow").hidden = !info.external;
    this.path();
  }
  path() {
    $("path").querySelector("span").textContent =
      "projects/" + $("project").value;
    $("path").title =
      "Copy " + this.state.host + "/projects/" + $("project").value;
    modelLabel();
  }
}
class Conversation {
  id = "";
  offset = 0;
  text = "";
  pending = false;
  select(id) {
    this.id = id;
    this.offset = 0;
    this.text = "";
    $("output").replaceChildren();
    $("stats").textContent = "";
    this.current = null;
    $("export").disabled = true;
    $("empty").hidden = !!id;
    $("history").value = id;
  }
  append(text) {
    const el = $("output"),
      bottom = el.scrollHeight - el.scrollTop - el.clientHeight < 70;
    this.text += text;
    for (const part of text.split(/(^===== .*? =====$)/gm)) {
      if (/^===== .* =====$/.test(part)) {
        const title = part.slice(6, -6);
        if (title === "END TURN") {
          if (this.current?.dataset.review) {
            try {
              const record = JSON.parse(
                this.current.textContent.slice(
                  this.current.textContent.indexOf("{"),
                ),
              );
              if (record.phase && record.summary) {
                const summary = document.createElement("div");
                summary.className = "turn";
                const heading = document.createElement("b");
                heading.textContent =
                  String(record.phase).replaceAll("_", " ") +
                  " · " +
                  (record.status || record.decision || "");
                summary.append(
                  heading,
                  document.createTextNode(record.summary),
                );
                this.current.parentElement.before(summary);
              }
            } catch {
              /* Always retain the original text even for partial receipts. */
            }
          }
          this.current = null;
          continue;
        }
        const fold =
          /reason|thinking|system|usage|context|REQUEST|RESPONSE|VALIDATED|EFFECTIVE|^USER$/i.test(
            title,
          );
        const box = document.createElement(fold ? "details" : "div");
        const heading = document.createElement(fold ? "summary" : "b");
        heading.textContent = title;
        box.className = fold ? "thinking" : "turn";
        this.current = document.createElement("div");
        if (
          ["VALIDATED FEEDBACK DECISION", "HARNESS EFFECTIVE REVIEW"].includes(
            title,
          )
        )
          this.current.dataset.review = "1";
        box.append(heading, this.current);
        el.append(box);
      } else if (part.trim()) {
        const target = this.current || el;
        for (const segment of part.split(/(```[^\n]*\n[\s\S]*?```)/g)) {
          if (segment.startsWith("```")) {
            const code = document.createElement("pre");
            code.textContent = segment
              .replace(/^```[^\n]*\n/, "")
              .replace(/```$/, "")
              .trimEnd();
            target.append(code);
          } else target.append(document.createTextNode(segment));
        }
      }
    }
    const rate = text.match(/[\d.]+ tokens\/s/g)?.at(-1);
    if (rate) $("stats").textContent = rate;
    if (bottom) el.scrollTop = el.scrollHeight;
  }
  async poll() {
    if (this.pending) return;
    this.pending = true;
    try {
      const info = await api("info");
      if (
        !settings.state ||
        settings.state.active !== info.active ||
        info.history.length !== settings.state.history.length
      ) {
        settings.refresh(info);
        options(
          "history",
          [
            ["", "New task"],
            ...info.history.map((k) => [k, info.titles[k] || k]),
          ],
          this.id,
        );
        if (!this.id && info.active) this.select(info.active);
      }
      $("status").textContent = info.status;
      $("send").hidden = !!info.active;
      $("stop").hidden = !info.active;
      if (this.id) {
        const id = this.id;
        let more = true;
        while (more && this.id === id) {
          const offset = this.offset;
          const event = await api("events?id=" + id + "&offset=" + offset);
          if (id !== this.id || offset !== this.offset) break;
          more = event.more;
          $("export").disabled = more || info.active === id;
          if (!event.size) break;
          this.offset += event.size;
          this.append(event.text);
        }
      }
    } catch (e) {
      error(e);
    } finally {
      this.pending = false;
    }
  }
  async start(route, data) {
    const result = await api(route, data);
    this.select(result.id);
    $("models").close();
    document.querySelector("aside").classList.remove("show");
    await this.poll();
  }
}
const settings = new Settings(),
  chat = new Conversation();
bind("theme", () => {
  localStorage.dark = document.documentElement.classList.toggle("dark");
});
document.documentElement.classList.toggle(
  "dark",
  localStorage.dark !== "false",
);
function modelLabel() {
  const file = $("file").value;
  $("modelLabel").textContent =
    file.replace(/-00001-of-\d{5}/, "").replace(".gguf", "") +
    ($("mtp").checked ? " · MTP" : "");
  $("file").title = file;
}
bind("mtp", modelLabel, "change");
bind("hostReview", () => {
  $("reviewCommand").textContent = chat.id
    ? "python3 -m paranoai.review " + chat.id
    : "Select a run first.";
  $("review").showModal();
});
bind("settings", () =>
  document.querySelector("aside").classList.toggle("show"),
);
bind("project", () => settings.path(), "input");
bind("path", () => navigator.clipboard.writeText($("path").title.slice(5)));
bind(
  "preset",
  () => {
    settings.apply();
    modelLabel();
  },
  "change",
);
bind("savePreset", async () => {
  const name = prompt("Preset name");
  if (!name) return;
  if (settings.profiles[name]) throw Error("Choose a new name");
  await api("preset", { name, settings: settings.read() });
  settings.refresh(await api("info"));
  $("preset").value = name;
});
bind("history", () => chat.select($("history").value), "change");
bind("new", () => {
  chat.select("");
  $("prompt").focus();
});
bind("stop", () => api("stop", {}));
bind("send", async () => {
  const p = settings.read();
  if (!settings.state.models.includes(p.file) && !$("external").checked)
    return $("models").showModal();
  if (!$("prompt").value.trim()) return $("prompt").focus();
  await chat.start("run", {
    ...p,
    mode: document.querySelector("[name=mode]:checked").value,
    project: $("project").value,
    prompt: $("prompt").value,
    access: $("access").checked,
    internet: $("internet").checked,
    external: $("external").checked,
  });
  $("prompt").value = "";
});
bind("manage", () => $("models").showModal());
bind("remove", async () => {
  const file = $("file").value;
  if (!confirm("Delete all installed shards of " + file + "?")) return;
  await api("remove", { file });
  settings.refresh(await api("info"));
  $("notice").textContent = "Removed";
});
bind(
  "file",
  () => {
    const known = Object.values(settings.state.presets).find(
      (p) => p.file === $("file").value,
    );
    $("mtp").checked = known?.mtp ?? false;
    if (!known) $("budget").value = 0;
    modelLabel();
  },
  "change",
);
bind("download", async () => {
  await chat.start("download", {
    repo: $("repo").value,
    file: $("remote").value,
    token: $("token").value,
  });
  $("token").value = "";
});
async function upload(files, image) {
  if (image && !$("access").checked)
    throw Error("Project access required for attachments");
  for (const f of files) {
    const params = new URLSearchParams({
      file: image ? "image." + f.type.split("/")[1] : f.name,
    });
    if (image) params.set("project", $("project").value);
    else $("notice").textContent = "Uploading " + f.name;
    const { file } = await api("upload?" + params, f);
    if (image) $("prompt").value += " /project/" + file + " ";
  }
  if (!image) {
    settings.refresh(await api("info"));
    const selected = Array.from(files)
      .map((f) => f.name)
      .sort()[0];
    if (!settings.state.models.includes(selected))
      throw Error("Upload all shards including the first file");
    $("file").value = selected;
    $("file").dispatchEvent(new Event("change"));
    $("notice").textContent = "Installed";
  }
}
bind("attach", () => $("image").click());
for (const [id, image] of [
  ["gguf", false],
  ["image", true],
])
  bind(id, () => upload($(id).files, image), "change");
for (const [id, image] of [
  ["drop", false],
  ["prompt", true],
]) {
  bind(id, (e) => e.preventDefault(), "dragover");
  bind(
    id,
    (e) => {
      e.preventDefault();
      return upload(e.dataTransfer.files, image);
    },
    "drop",
  );
}
bind(
  "prompt",
  (e) => {
    if (e.clipboardData.files.length) {
      e.preventDefault();
      return upload(e.clipboardData.files, true);
    }
  },
  "paste",
);
bind("export", () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify({ version: 1, text: chat.text })], {
      type: "application/json",
    }),
  );
  a.download = (chat.id || "conversation") + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
bind("import", () => $("archive").click());
bind(
  "archive",
  async () => {
    const result = await api(
      "import",
      JSON.parse(await $("archive").files[0].text()),
    );
    chat.select(result.id);
    await chat.poll();
  },
  "change",
);
// Draw an iris from fine traces. The wave envelope follows the outline of an eye.
function iris() {
  const ctx = $("eye").getContext("2d");
  ctx.clearRect(0, 0, 1080, 310);
  const dark = document.documentElement.classList.contains("dark");
  ctx.strokeStyle = dark ? "#ffb56b" : "#ad4500";
  ctx.save();
  ctx.translate(540, 155);
  for (let i = -25; i <= 25; i++) {
    ctx.globalAlpha = 0.25 + 0.6 * Math.abs(i / 25);
    ctx.beginPath();
    for (let x = -530; x <= 530; x += 2) {
      const u = Math.abs(x);
      const y =
        i * 5.35 * Math.exp(-(u * u) / 42600) +
        Math.sin(u / 65 + i * 0.09) * 42 * Math.sin((Math.PI * u) / 530);
      ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
  ctx.fillStyle = dark ? "#101113" : "#fff";
  ctx.beginPath();
  ctx.arc(0, 0, 99, 0, Math.PI * 2);
  ctx.fill();
  for (let i = 0; i < 222; i++) {
    ctx.rotate((Math.PI * 2) / 222);
    ctx.lineWidth = 1.8;
    ctx.globalAlpha = 0.5 + 0.5 * Math.cos(i * 13) ** 2;
    ctx.beginPath();
    ctx.moveTo(41 + 10 * Math.sin(i * 19) ** 2, 0);
    ctx.lineTo(79 + 17 * Math.cos(i * 7) ** 2, 0);
    ctx.stroke();
  }
  ctx.restore();
}
iris();
bind("theme", iris);
chat.poll();
setInterval(() => chat.poll(), 1100);
