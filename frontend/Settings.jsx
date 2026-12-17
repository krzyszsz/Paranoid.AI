import { useEffect, useRef, useState } from "preact/hooks";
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
  ExternalLink,
  X,
  Download,
  Trash2,
} from "lucide-preact";
import { modelName, chooseModel, profile } from "./session.js";

const fields = {
  context: [
    "Context tokens",
    "Space for your prompt, conversation and answer, measured in pieces of text called tokens. Larger windows use more memory.",
    8192,
    262144,
  ],
  temperature: [
    "Temperature",
    "Lower values make answers more predictable. Higher values encourage different ideas.",
    0,
    2,
    0.01,
  ],
  budget: [
    "Thinking tokens",
    "How much reasoning to request before the answer. More can take longer. Zero sends no thinking limit, suitable for non-reasoning models.",
    0,
  ],
  critical: [
    "Critical thinking tokens",
    "Extra thinking for difficult Harness reviews and repairs. Zero automatically uses up to four times the normal budget, within the output limit.",
    0,
  ],
  top_k: [
    "Top K",
    "Keep only this many likely choices for each next piece of text. Zero removes this filter.",
    0,
    500,
  ],
  top_p: [
    "Top P",
    "How much of the probability range to keep. Lower values leave fewer unlikely choices. One removes this filter.",
    0.01,
    1,
    0.01,
  ],
  batch: [
    "Microbatch",
    "How much input to process at once. Reduce this if loading a long prompt runs out of memory.",
    32,
    2048,
  ],
  layers: [
    "GPU layers",
    "999 offloads all eligible layers. Reduce to move work to the CPU.",
    0,
    999,
  ],
  cache: [
    "Prompt cache (MiB)",
    "Memory for reusing earlier input. This can speed up reviews. Zero disables this extra cache.",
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
export function Host({ api, options, info, prompt, close }) {
  const dialog = useRef(null);
  const [task, setTask] = useState(prompt);
  const [enabled, enable] = useState(false);
  const [command, setCommand] = useState("");
  const [error, report] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, copy] = useState(false);
  useEffect(() => dialog.current.showModal(), []);
  const installed = info.models.includes(options.file);
  async function prepare() {
    report("");
    setBusy(true);
    try {
      const { id } = await api.request("host-request", {
        prompt: task,
        settings: options,
      });
      if (!/^[0-9a-f]{64}$/.test(id)) throw Error("Invalid request ID");
      setCommand("python3 -m paranoid_ai.host --request " + id);
    } catch (err) {
      report(err.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <dialog id="review" ref={dialog} onClose={close}>
      <Close />
      <h2>Host execution</h2>
      <p class="danger">
        No sandbox. Commands run as your user, without asking again.
      </p>
      <p>
        Harness can change services, delete files or send secrets online.
        Browser permissions do not apply. Only use trusted models, tasks and
        projects.
      </p>
      <p class="hostModel">Local model: {modelName(options.file)}</p>
      {!installed ? (
        <p>Install this model in Manage models first.</p>
      ) : command ? (
        <>
          <p>
            Run from the checkout in a Linux terminal within 10 minutes. Check
            the task and folder before confirming. The command works once.
          </p>
          <code id="reviewCommand">{command}</code>
          <button
            id="copyCommand"
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(command);
                copy(true);
              } catch {
                report("Select the command above and copy it manually.");
              }
            }}
          >
            <Copy />
            {copied ? "Copied" : "Copy command"}
          </button>
        </>
      ) : (
        <>
          <label for="hostTask">
            One task in host-work (Linux, Python 3.11+)
          </label>
          <textarea
            id="hostTask"
            rows="4"
            value={task}
            onInput={(e) => setTask(e.target.value)}
          />
          <label class="ack">
            <input
              id="hostConsent"
              type="checkbox"
              checked={enabled}
              onChange={(e) => enable(e.target.checked)}
            />{" "}
            Allow host access for this task after terminal confirmation
          </label>
          <button
            id="prepareHost"
            class="primary"
            disabled={!enabled || !task.trim() || busy}
            onClick={prepare}
          >
            <Terminal />
            Prepare terminal command
          </button>
        </>
      )}
      <div role="alert">{error}</div>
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
  openHost,
}) {
  const profiles = { ...info.presets, ...info.custom };
  const set = (name, value) => setOptions((old) => ({ ...old, [name]: value }));
  const select = (id, p) => {
    setPreset(id);
    setOptions(p);
  };
  const location = info.host + "/projects/" + project;
  const [copied, copy] = useState(false);
  const files = [
    ...new Set([options.file, ...info.models, ...info.unfinished]),
  ];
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
      <div class="field">
        <label for="project">Project</label>
        <Help text="The folder inside data/projects that Harness may edit. Use a short name with letters, numbers, dots, dashes or underscores. New folders are created on first use." />
        <input
          id="project"
          list="projects"
          value={project}
          maxlength="80"
          onInput={(e) => setProject(e.target.value)}
        />
      </div>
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
      <div class="field">
        <label for="preset">Preset</label>
        <Help text="Choose the memory you can spare for the model, leaving room for other apps. This sets a suggested model and its defaults. Use Manage models to install it." />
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
      </div>
      <div class="field">
        <label for="file">Model</label>
        <Help text="Choose an installed GGUF model. Switching models loads matching defaults when available. Save any custom settings first." />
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
              {(info.models.includes(k)
                ? ""
                : info.unfinished.includes(k)
                  ? "Incomplete: "
                  : "Not installed: ") + modelName(k)}
            </option>
          ))}
        </select>
      </div>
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
          help="Multi-token prediction can speed up replies by drafting several tokens at once. Turn it off unless both model and engine support it."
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
      <button id="hostReview" onClick={openHost}>
        <Terminal />
        Host execution
      </button>
    </aside>
  );
}
export function Library({
  api,
  info,
  options,
  refresh,
  selectFile,
  start,
  installed,
}) {
  const unfinished = info.unfinished.includes(options.file);
  const tokenInput = useRef(null);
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
    <dialog
      id="models"
      aria-labelledby="libraryTitle"
      onClose={() => {
        tokenInput.current.value = "";
        report("");
      }}
    >
      <Close />
      <h2 id="libraryTitle">Model library</h2>
      <form
        class="download"
        method="post"
        onSubmit={guarded(async (e) => {
          const data = Object.fromEntries(new FormData(e.target));
          e.target.elements.token.value = "";
          await start("download", data);
        })}
      >
        <div class="hubAccess">
          <label for="token">
            {info.token_saved
              ? "Hugging Face token saved"
              : "Hugging Face read token required"}
          </label>
          <p id="tokenHint">
            {info.token_saved
              ? "Leave blank to use your saved token."
              : "Saved locally in data/.huggingface for future downloads."}
          </p>
          <input
            ref={tokenInput}
            type="password"
            name="token"
            id="token"
            aria-describedby="tokenHint"
            required={!info.token_saved}
            placeholder={info.token_saved ? "Replace token" : "hf_..."}
            autocomplete="off"
            spellcheck={false}
            maxlength="1024"
          />
          <a
            href="https://huggingface.co/settings/tokens"
            target="_blank"
            rel="noopener noreferrer"
          >
            Create a read token <ExternalLink />
          </a>
        </div>
        <p id="notice" role="status">
          {notice}
        </p>
        <label>
          Hugging Face repository
          <Help text="The owner and repository name on huggingface.co, for example Qwen/Qwen2.5-Coder-3B-Instruct-GGUF. The preset fills this in for you." />
          <input
            required
            id="repo"
            name="repo"
            defaultValue={options.repo || ""}
          />
        </label>
        <label>
          File in repository
          <Help text="Use the exact GGUF filename with any subfolder. For a split model, enter the first file; the rest download automatically." />
          <input
            required
            id="remote"
            name="file"
            defaultValue={(options.folder || "") + options.file}
          />
        </label>
        <button class="primary" id="download" disabled={busy}>
          <Download />
          {unfinished ? "Resume download" : "Download"}
        </button>
      </form>
      <label id="drop" onDragOver={(e) => e.preventDefault()} onDrop={upload}>
        Drop GGUF files or browse (no token needed)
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
        disabled={busy || (!installed && !unfinished)}
        onClick={guarded(async () => {
          if (!confirm("Remove all shards of " + options.file + "?")) return;
          await api.request("remove", { file: options.file });
          await refresh();
          report("Removed");
        })}
      >
        <Trash2 />
        {unfinished ? "Remove incomplete files" : "Remove selected model"}
      </button>
    </dialog>
  );
}
