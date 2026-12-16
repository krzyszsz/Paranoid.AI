import { useState } from "preact/hooks";
import {
  FolderOpen,
  Folder,
  Copy,
  Cpu,
  PackageOpen,
  ShieldCheck,
  Bookmark,
  Terminal,
  Info,
  X,
  Download,
  Trash2,
} from "lucide-preact";
import { modelName, chooseModel, profile } from "./session.js";

const fields = {
  context: ["Context tokens", "Input and output combined.", 8192, 262144],
  temperature: ["Temperature", "Lower values reduce variation.", 0, 2, 0.01],
  budget: ["Thinking tokens", "Zero for non-reasoning models.", 0],
  critical: [
    "Critical thinking tokens",
    "Zero uses up to four times the normal budget, within the output limit.",
    0,
  ],
  top_k: ["Top K", "Candidate tokens per step.", 0, 500],
  top_p: ["Top P", "Cumulative probability threshold.", 0.01, 1, 0.01],
  batch: ["Microbatch", "Tokens per prompt evaluation step.", 32, 2048],
  layers: [
    "GPU layers",
    "999 offloads all eligible layers. Reduce to move work to the CPU.",
    0,
    999,
  ],
  cache: [
    "Prompt cache (MiB)",
    "RAM for returning to previous prompts.",
    0,
    8192,
  ],
  memory: [
    "Server limit (GiB)",
    "Docker memory limit, capped at 46 GiB. GPU allocations may not be counted.",
    4,
    48,
  ],
  repairs: [
    "Implementation attempts",
    "Maximum attempts per step, including the first.",
    1,
  ],
  pushbacks: [
    "Strict reviews",
    "Review rounds before considering compromise.",
    0,
  ],
  compromises: [
    "Compromise reviews",
    "Rounds that may accept documented limitations.",
    0,
  ],
  final_reviews: ["Final reviews", "Review rounds on the complete project.", 0],
  retries: [
    "Approach attempts",
    "Total plans allowed, including the first.",
    1,
  ],
};
export function Help({ text }) {
  return (
    <span class="help">
      <button
        type="button"
        title={text}
        aria-label={text}
        onClick={(e) => {
          e.preventDefault();
          e.currentTarget.nextElementSibling.showPopover();
        }}
      >
        <Info />
      </button>
      <span popover="auto" class="explanation">
        {text}
      </span>
    </span>
  );
}
function Toggle({ id, checked, onChange, label, help }) {
  return (
    <div class="check">
      <label for={id}>{label}</label>
      <Help text={help} />
      <input
        type="checkbox"
        id={id}
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
    </div>
  );
}
function Close() {
  return (
    <form method="dialog">
      <button title="Close" aria-label="Close">
        <X />
      </button>
    </form>
  );
}
export function Host() {
  return (
    <dialog id="review">
      <Close />
      <h2>Host execution</h2>
      <p class="danger">
        No sandbox. Commands run as your user, without asking again.
      </p>
      <p>
        One task can read, delete or send files anywhere your account can reach
        and modify services. Model review cannot prevent every mistake. Avoid
        untrusted prompts, projects and unrestricted models.
      </p>
      <p>
        Start a separate session from the checkout. Enter the task and confirm
        in your terminal. Browser permissions do not apply.
      </p>
      <code id="reviewCommand">python3 -m paranoai.host</code>
    </dialog>
  );
}
export function Sidebar({
  info,
  options,
  setOptions,
  preset,
  setPreset,
  project,
  setProject,
  permissions,
  setPermissions,
  api,
  refresh,
  act,
  visible,
  manage,
}) {
  const profiles = { ...info.presets, ...info.custom };
  const set = (name, value) => setOptions((old) => ({ ...old, [name]: value }));
  const select = (id, p) => {
    setPreset(id);
    setOptions(p);
  };
  const location = info.host + "/projects/" + project;
  const [copied, copy] = useState(false);
  const files = [...new Set([options.file, ...info.models])];
  const permission = (key) => (value) =>
    setPermissions((old) => ({ ...old, [key]: value }));
  const save = act(async () => {
    const name = prompt("Preset name");
    if (!name) return;
    if (profiles[name]) throw Error("Choose a new name");
    await api.request("preset", { name, settings: options });
    await refresh();
    setPreset(name);
  });
  return (
    <aside class={visible ? "show" : ""}>
      <h3>
        <FolderOpen />
        Workspace
      </h3>
      <label>
        Project
        <input
          id="project"
          list="projects"
          value={project}
          maxlength="80"
          onInput={(e) => setProject(e.target.value)}
        />
      </label>
      <datalist id="projects">
        {info.projects.map((k) => (
          <option key={k} value={k} />
        ))}
      </datalist>
      <button
        id="path"
        title={"Copy " + location}
        onClick={act(async () => {
          await navigator.clipboard.writeText(location);
          copy(true);
          setTimeout(() => copy(false), 1500);
        })}
      >
        <Folder />
        <span>{copied ? "Path copied" : "projects/" + project}</span>
        <Copy />
      </button>
      <h3>
        <Cpu />
        Inference
      </h3>
      <label>
        Preset
        <select
          id="preset"
          value={preset}
          onChange={(e) =>
            select(e.target.value, profile(profiles[e.target.value]))
          }
        >
          {!preset && <option value="">Custom</option>}
          {Object.keys(profiles).map((k) => (
            <option key={k} value={k}>
              {info.presets[k] && k !== "Original"
                ? k +
                  " GB · " +
                  (k === "48"
                    ? "Swift QUASAR"
                    : info.presets[k].repo.split("-")[2] + " Coder")
                : k}
            </option>
          ))}
        </select>
      </label>
      <label>
        Model
        <select
          id="file"
          title={options.file}
          value={options.file}
          onChange={(e) =>
            select(...chooseModel(profiles, options, e.target.value))
          }
        >
          {files.map((k) => (
            <option key={k} value={k}>
              {modelName(k) +
                (info.models.includes(k) ? "" : " (not installed)")}
            </option>
          ))}
        </select>
      </label>
      <button id="manage" onClick={manage}>
        <PackageOpen />
        Manage models
      </button>
      <h3>
        <ShieldCheck />
        Permissions
      </h3>
      <Toggle
        id="access"
        checked={permissions.access}
        onChange={permission("access")}
        label="Project files"
        help="Harness can modify the selected folder. Off uses temporary storage. Direct only receives your prompt."
      />
      <Toggle
        id="internet"
        checked={permissions.internet}
        onChange={permission("internet")}
        label="Internet"
        help="Tools may send project contents online. Off isolates the worker from external networks."
      />
      <details>
        <summary>Advanced</summary>
        <div id="numbers">
          {Object.entries(fields).map(([k, [label, hint, min, max, step]]) => (
            <div key={k}>
              <label for={k}>{label}</label>
              <Help text={hint} />
              <input
                id={k}
                type="number"
                min={min}
                max={max}
                step={step || 1}
                value={options[k]}
                onInput={(e) =>
                  set(k, e.target.value === "" ? "" : Number(e.target.value))
                }
              />
            </div>
          ))}
        </div>
        <Toggle
          id="mtp"
          checked={options.mtp}
          onChange={(v) => set("mtp", v)}
          label="Native MTP"
          help="Speculative decoding requires a compatible model and engine."
        />
        {info.external && (
          <Toggle
            id="external"
            checked={permissions.external}
            onChange={permission("external")}
            label="External engine"
            help="Use the administrator-configured inference endpoint instead of local loading. Requires internet access."
          />
        )}
        <button id="savePreset" onClick={save}>
          <Bookmark />
          Save preset
        </button>
      </details>
      <button
        id="hostReview"
        onClick={() => document.querySelector("#review").showModal()}
      >
        <Terminal />
        Host execution
      </button>
    </aside>
  );
}
export function Library({
  api,
  options,
  refresh,
  selectFile,
  start,
  installed,
}) {
  const [notice, report] = useState("");
  const [busy, setBusy] = useState(false);
  const guarded = (fn) => async (e) => {
    e.preventDefault();
    if (busy) return;
    report("");
    setBusy(true);
    try {
      await fn(e);
    } catch (error) {
      report(error.message);
    } finally {
      setBusy(false);
    }
  };
  const upload = guarded(async (e) => {
    const files = [...(e.dataTransfer?.files || e.target.files)];
    if (!files.length) return;
    for (const f of files) {
      report("Uploading " + f.name);
      await api.upload(f);
    }
    const state = await refresh();
    const first = files[0].name.replace(
      /-\d{5}-of-(\d{5})\.gguf$/,
      "-00001-of-$1.gguf",
    );
    if (!state.models.includes(first))
      throw Error("Select all GGUF shards, including the first.");
    selectFile(first, state);
    report("Installed");
  });
  return (
    <dialog id="models">
      <Close />
      <h2>Model library</h2>
      <form
        class="download"
        onSubmit={guarded(async (e) => {
          const data = Object.fromEntries(new FormData(e.target));
          e.target.elements.token.value = "";
          await start("download", data);
        })}
      >
        <label>
          Hugging Face repository
          <input
            required
            id="repo"
            name="repo"
            defaultValue={options.repo || ""}
          />
        </label>
        <label>
          File in repository
          <input
            required
            id="remote"
            name="file"
            defaultValue={(options.folder || "") + options.file}
          />
        </label>
        <label>
          Access token (optional, saved locally)
          <input type="password" name="token" id="token" autocomplete="off" />
        </label>
        <button class="primary" id="download" disabled={busy}>
          <Download />
          Download
        </button>
      </form>
      <label id="drop" onDragOver={(e) => e.preventDefault()} onDrop={upload}>
        Drop GGUF files or browse
        <input
          type="file"
          id="gguf"
          multiple
          accept=".gguf"
          disabled={busy}
          onChange={upload}
        />
      </label>
      <button
        id="remove"
        disabled={busy || !installed}
        onClick={guarded(async () => {
          if (!confirm("Remove all shards of " + options.file + "?")) return;
          await api.request("remove", { file: options.file });
          await refresh();
          report("Removed");
        })}
      >
        <Trash2 />
        Remove selected model
      </button>
      <p id="notice" role="status">
        {notice}
      </p>
    </dialog>
  );
}
