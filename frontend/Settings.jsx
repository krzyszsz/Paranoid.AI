import { createContext, Fragment } from "preact";
import {
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";
import { budgetError, numericEdit, projectName } from "./validation.js";
import { inactiveReason, toolRetries } from "./settings.js";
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
  Network,
  TriangleAlert,
  RotateCcw,
  LoaderCircle,
  Pause,
} from "lucide-preact";
import { modelName, chooseModel, profile, retryDefaults } from "./session.js";

const fields = {
  context: [
    "Context tokens",
    "Space for your prompt, conversation and answer, measured in pieces of text called tokens. Larger windows use more memory.",
    8192,
    1048576,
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
    "How much reasoning to request before answering. Higher values can take longer and leave less room for the answer. Zero leaves this up to the model.",
    0,
    1048576,
  ],
  critical: [
    "Critical thinking tokens",
    "For difficult reviews and repairs, zero means automatic: up to twice the normal budget (16,384 tokens by default). A manual limit must be at least the normal budget.",
    0,
    1048576,
  ],
  top_k: [
    "Top K",
    "Keep only this many likely choices for each next piece of text. Zero removes this filter.",
    0,
    500,
  ],
  top_p: [
    "Top P",
    "Keep likely choices until their combined probability reaches this value. Lower values make replies more predictable. One removes this filter.",
    0.01,
    1,
    0.01,
  ],
  batch: [
    "Microbatch",
    "Tokens processed together when reading a prompt. Smaller batches use less working memory but can slow down long prompts.",
    32,
    2048,
  ],
  layers: [
    "GPU layers",
    "999 runs all eligible layers on the GPU. Zero moves them to the CPU. Fewer GPU layers can save graphics memory, but still need system RAM and may be slower.",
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
    "Docker limits the model server to this much system memory (up to 46 GiB). The preset name refers to the whole machine's budget. GPU memory may be counted separately.",
    4,
    46,
  ],
};
const retryFields = {
  retries: [
    "Approach attempts",
    "Total plans from scratch, including the first. One means no restart. If the limit is reached with work outstanding, Harness reports what was completed and what remains.",
    1,
  ],
  analysis_attempts: [
    "Analysis attempts",
    "Tries to understand the request per approach, including the first. Consulting an optional skill does not use a retry.",
    1,
  ],
  requirements_attempts: [
    "Requirements attempts",
    "Tries to clarify what the result must satisfy, including the first draft.",
    1,
  ],
  plan_attempts: [
    "Plan review attempts",
    "Reviews of a plan, including the first. More attempts allow revisions without restarting the whole approach.",
    1,
  ],
  repairs: [
    "Implementation attempts",
    "Tries per step, including the first. The total of strict and compromise reviews is a second limit. The smaller limit applies.",
    1,
  ],
  pushbacks: [
    "Strict reviews",
    "Strict rounds come before compromise reviews. Zero skips them. Without a limit, every review is strict. Keep at least one type of review.",
    0,
  ],
  compromises: [
    "Compromise reviews",
    "After strict reviews, these rounds can accept a useful partial result with documented limitations. Set to zero to skip this stage.",
    0,
  ],
  final_reviews: [
    "Final corrections",
    "Extra repair rounds after checking the whole result against the original request. Zero keeps the final check but skips corrections.",
    0,
  ],
  repeat_limit: [
    "Unchanged results",
    "After this many unchanged results, Harness asks for a different approach and can stop the step if progress stalls. Blank disables this check.",
    1,
  ],
  request_attempts: [
    "Model request attempts",
    "Tries per regular model call, including the first, for temporary connection or server failures. This does not restart the task.",
    1,
  ],
  compaction_retries: [
    "Summary retries",
    "Extra tries to repair a poor history summary. Zero skips these repairs, not history compaction.",
    0,
  ],
};

const unlimitedWarning =
  "Leave blank for no limit. Not recommended: this can cause infinite loops.";

const EditContext = createContext(null);

// Only committed values belong to the shared workspace. A text input keeps
// incomplete numbers ("-", "1e") distinct from an intentional empty limit.
function DraftInput({ id, label, value, validate, commit, ...props }) {
  const { scope, notify } = useContext(EditContext);
  const [draft, edit] = useState(null);
  const accepted = String(value ?? "");
  const result = draft === null ? null : validate(draft);
  useLayoutEffect(() => {
    if (draft !== null) {
      edit(null);
      notify(label + " changed in the workspace. Draft discarded.");
    }
  }, [accepted, id === "project" ? null : scope, props.disabled]);
  return (
    <input
      {...props}
      id={id}
      value={draft ?? accepted}
      aria-invalid={result?.error ? "true" : undefined}
      title={result?.error}
      onFocus={(e) =>
        e.currentTarget.parentElement.scrollIntoView({ block: "nearest" })
      }
      onInput={(e) => edit(e.currentTarget.value)}
      onKeyDown={(e) => {
        if (e.isComposing) return;
        if (e.key === "Escape" && draft !== null) {
          e.stopPropagation();
          edit(null);
        } else if (e.key === "Enter") e.currentTarget.blur();
      }}
      onBlur={(e) => {
        if (draft === null || props.disabled) return;
        edit(null);
        if (result.error) {
          notify(
            `${label}: ${result.error} Restored ${accepted || "No limit"}.`,
            e.currentTarget,
          );
        } else {
          notify(result.notice || "");
          if (result.value !== value) commit(result.value, result.reset);
        }
      }}
    />
  );
}

function NumberField({ name, spec, options, set, optional = false }) {
  const [label, hint] = spec;
  const { external, mode } = useContext(EditContext);
  const inactive = inactiveReason(name, options, external);
  return (
    <div class="field">
      <label for={name}>
        {label}
        {inactive && " (inactive)"}
      </label>
      <Help
        text={
          inactive
            ? inactive + " " + hint
            : name in retryDefaults
              ? hint + " " + unlimitedWarning
              : hint
        }
      />
      <DraftInput
        id={name}
        disabled={!!inactive}
        aria-description={inactive}
        label={label}
        inputMode={spec[4] ? "decimal" : "numeric"}
        placeholder={optional ? "No limit" : undefined}
        value={options[name]}
        validate={(raw) =>
          numericEdit(raw, name, spec, optional, options, external, mode)
        }
        commit={(value, reset) => set(name, value, reset)}
      />
    </div>
  );
}

function RetryLimits({ options, set, setOptions }) {
  const unlimited = Object.keys(retryDefaults).filter(
    (key) => options[key] === null && !inactiveReason(key, options),
  ).length;
  const summary =
    options.retries === 1 ? "No restart" : options.retries + " plans";
  return (
    <details id="retryLimits">
      <summary>
        Harness retries
        <small class={unlimited ? "danger" : ""}>
          {unlimited ? unlimited + " unlimited" : summary}
        </small>
      </summary>
      <div class="limitNote">
        <span class={unlimited ? "danger" : ""} role="note">
          {unlimited > 0 && <TriangleAlert />} {unlimitedWarning}
        </span>
        <button
          id="resetRetries"
          title="Restore all retry defaults"
          aria-label="Restore all retry defaults"
          onClick={() => setOptions((old) => ({ ...old, ...retryDefaults }))}
        >
          <RotateCcw />
        </button>
      </div>
      {Object.entries(retryFields).map(([name, spec]) => (
        <NumberField key={name} optional {...{ name, spec, options, set }} />
      ))}
    </details>
  );
}

export function Help({ text, title = text }) {
  return (
    <span class="help">
      <button
        type="button"
        title={title}
        aria-label={title}
        onClick={(e) => {
          e.preventDefault();
          const panel = e.currentTarget.nextElementSibling;
          panel.showPopover();
          panel.scrollTop = 0;
        }}
      >
        <Info />
      </button>
      <span popover="auto" class="explanation" tabIndex={0}>
        {title !== text && <strong>{title}</strong>}
        {text}
      </span>
    </span>
  );
}
function Toggle({ id, checked, onChange, label, help, helpTitle }) {
  return (
    <div class="check">
      <label for={id}>{label}</label>
      <Help text={help} title={helpTitle} />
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
  const [unattended, setUnattended] = useState(false);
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
        unattended,
      });
      if (!/^[0-9a-f]{64}$/.test(id)) throw Error("Invalid request ID");
      setCommand(
        "python3 -m paranoid_ai.host --request " +
          id +
          (unattended ? " --unattended" : ""),
      );
    } catch (err) {
      report(err.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <dialog id="review" ref={dialog} onClose={close}>
      <Close />
      <h2>
        <Terminal /> Host execution
      </h2>
      <p class="danger">
        No sandbox. Commands run with your account's full access.
      </p>
      <p>
        Harness can change services, delete files or send secrets online.
        Project and Internet switches do not apply. Never use untrusted or
        uncensored models on the host.
      </p>
      <p class="hostModel">Local model: {modelName(options.file)}</p>
      {!installed ? (
        <p>Install this model in Manage models first.</p>
      ) : command ? (
        <>
          <p>
            Start this separate process in a Linux terminal from the app folder
            within 10 minutes. Review the task and working folder before
            confirming. The command works once. Stop a host run in that terminal
            with Ctrl+C.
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
          <fieldset id="approvalMode">
            <legend>Terminal approval</legend>
            {[
              [
                false,
                "Ask every time",
                "Review each model command and file write. Allow once, allow the rest of this task, or stop. A command can start other processes.",
              ],
              [
                true,
                "Unattended",
                "Approve once for the entire task. No further prompts.",
              ],
            ].map(([value, title, detail]) => (
              <label key={title}>
                <input
                  type="radio"
                  name="approval"
                  id={value ? "unattended" : "reviewEach"}
                  checked={unattended === value}
                  disabled={busy}
                  onChange={() => {
                    setUnattended(value);
                    enable(false);
                  }}
                />
                <span>
                  <b>{title}</b>
                  {detail}
                </span>
              </label>
            ))}
          </fieldset>
          <label for="hostTask">
            One task in host-work (Linux, Python 3.11+)
          </label>
          <textarea
            id="hostTask"
            rows="4"
            disabled={busy}
            value={task}
            onInput={(e) => {
              setTask(e.target.value);
              enable(false);
            }}
          />
          <label class="ack">
            <input
              id="hostConsent"
              disabled={busy}
              type="checkbox"
              checked={enabled}
              onChange={(e) => enable(e.target.checked)}
            />{" "}
            {unattended
              ? "Allow unattended host access for this task"
              : "Allow host access with approval for each action"}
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
function ApiFields({ connection, change }) {
  const field = (key, label, hint, placeholder, type = "text") => (
    <div class="field">
      <label for={"api-" + key}>{label}</label>
      <Help text={hint} />
      <input
        id={"api-" + key}
        type={type}
        title={type === "url" ? connection[key] : undefined}
        autoComplete="off"
        spellCheck={false}
        placeholder={placeholder}
        value={connection[key]}
        onInput={(e) =>
          change({
            ...connection,
            ...(["base_url", "header"].includes(key) && { api_key: "" }),
            [key]: e.target.value,
          })
        }
      />
    </div>
  );
  return (
    <>
      <p class="api-note">
        This server receives prompts, attachments and any project content or
        command output used by the model.
      </p>
      {field(
        "base_url",
        "API base URL",
        "Enter an OpenAI-compatible base URL, usually ending in /v1. For a server on this machine, use host.docker.internal instead of localhost and allow connections from Docker. Use HTTPS for remote servers.",
        "https://server.example/v1",
        "url",
      )}
      {field(
        "model",
        "Model ID",
        "Use the exact model name expected by the server. No local weights are needed.",
        "provider/model",
      )}
      {field(
        "api_key",
        "API key (optional)",
        "Sent as Authorization: Bearer by default. Kept only in this tab until you reload or change the connection. Leave blank for an open server.",
        "No authentication",
        "password",
      )}
      <details class="api-header">
        <summary>Authentication header</summary>
        {field(
          "header",
          "Header name",
          "Authorization adds Bearer automatically. For a custom header such as X-API-Key the key is sent as entered. Changing this clears the key.",
          "Authorization",
        )}
      </details>
    </>
  );
}

function SkillPicker({ api, value, change }) {
  const [notes, setNotes] = useState(null);
  const [error, setError] = useState("");
  const [query, filter] = useState("");
  const ids = Object.keys(notes || {});
  const available = value ?? ids;
  const load = async () => {
    setError("");
    try {
      setNotes(await api.request("skills"));
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <details
      id="skills"
      onToggle={(e) => {
        if (e.currentTarget.open && !notes) load();
      }}
    >
      <summary>
        Harness skills
        <small>{value == null ? "Auto" : value.length || "Off"}</small>
      </summary>
      {error ? (
        <p role="alert">
          {error} <button onClick={load}>Retry</button>
        </p>
      ) : !notes ? (
        <p role="status">Loading skills...</p>
      ) : (
        <>
          <div class="skillBar">
            {available.length} available
            <Help text="Harness can consult up to two relevant notes or none. Your request takes priority. Save a preset to reuse this selection." />
            <button onClick={() => change(null)}>All</button>
            <button onClick={() => change([])}>None</button>
          </div>
          <input
            type="search"
            aria-label="Filter skills"
            placeholder="Filter skills"
            value={query}
            onInput={(e) => filter(e.target.value)}
          />
          <div class="skillList">
            {ids
              .filter((id) => {
                const term = query.trim().toLowerCase();
                return (
                  id.includes(term.replaceAll(" ", "-")) ||
                  notes[id].toLowerCase().includes(term)
                );
              })
              .map((id) => (
                <Toggle
                  key={id}
                  id={"skill-" + id}
                  label={id.replaceAll("-", " ")}
                  helpTitle={"Skill: " + id.replaceAll("-", " ")}
                  help={notes[id]}
                  checked={available.includes(id)}
                  onChange={(enabled) =>
                    change(
                      enabled
                        ? [...available, id]
                        : available.filter((key) => key !== id),
                    )
                  }
                />
              ))}
          </div>
        </>
      )}
    </details>
  );
}

function ThinkingDepth({ levels, value, change }) {
  const labels = {
    off: "Off",
    low: "Low",
    medium: "Medium",
    high: "High",
    xhigh: "Extra high",
    max: "Maximum",
  };
  return (
    <div class="field">
      <label for="thinking">Thinking depth</label>
      <Help
        text={
          levels.high === "on"
            ? "This model supports thinking on or off. High turns it on. Token budgets limit how long it can think."
            : "Higher depth asks for more reasoning and may take longer. Token budgets are separate limits. Only levels supported by this model are shown."
        }
      />
      <select
        id="thinking"
        value={value}
        onChange={(e) => change("thinking", e.target.value)}
      >
        {Object.entries(levels).map(([key, native]) => (
          <option key={key} value={key}>
            {labels[key]}
            {native !== key ? " (" + native + ")" : ""}
          </option>
        ))}
      </select>
    </div>
  );
}

export function Sidebar(props) {
  const { options, choice, mode, preset, externalApi, notify } = props;
  const scope = JSON.stringify([
    mode,
    externalApi
      ? "api"
      : [preset, options.file, options.vram, choice.external, options.thinking],
  ]);
  return (
    <EditContext.Provider
      value={{ scope, notify, mode, external: choice.external }}
    >
      <Settings {...props} />
    </EditContext.Provider>
  );
}

function Settings({
  info,
  mode,
  externalApi,
  setExternalApi,
  localOptions,
  options,
  setOptions,
  select,
  selection,
  notify,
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
  operation,
  choice,
  task,
  blocked,
  manage,
  openHost,
}) {
  const profiles = { ...info.presets, ...info.custom };
  const Fields = info.session.missing ? "fieldset" : Fragment;
  const knownPreset = Object.hasOwn(profiles, preset);
  const { card, active, tools, images, network } = task;
  const endpoint = choice.external && !externalApi;
  const set = (name, value, reset) =>
    setOptions((old) => ({ ...old, [name]: value, ...reset }));
  const location = info.host + "/projects/" + project;
  const [copied, copy] = useState(false);
  const files = [
    ...new Set([localOptions.file, ...info.models, ...info.unfinished]),
  ];
  const permission = (key) => (value) =>
    setPermissions((old) => ({ ...old, [key]: value }));
  const chooseFile = (file) => {
    if (file === "external-api") {
      setExternalApi({
        base_url: "",
        model: "",
        api_key: "",
        header: "Authorization",
      });
      return;
    }
    if (file === "endpoint") return;
    if (choice.external && file === localOptions.file)
      return select(preset, localOptions);
    select(...chooseModel(profiles, localOptions, file));
  };
  const save = act(async () => {
    const name = prompt("Preset name");
    if (!name) return;
    if (profiles[name]) throw Error("Choose a new name");
    const previous = selection();
    await api.request("preset", { name, settings: options });
    await refresh();
    if (selection() === previous) setPreset(name);
    else notify("Preset saved. Your newer selection is still active.");
  });
  return (
    <aside class={visible ? "show" : ""}>
      <Fields class="sessionSettings" disabled={info.session.missing}>
      {operation && (
        <div id="staged" role="status">
          {operation.phase === "Paused" ? (
            <Pause />
          ) : (
            <LoaderCircle class="spin" />
          )}
          <div>
            <strong title={operation.file}>
              {[operation.phase, operation.name].filter(Boolean).join(" · ")}
            </strong>
            Changes apply to the next task.
          </div>
        </div>
      )}
      <h3>
        <FolderOpen />
        Workspace
      </h3>
      <div class="field">
        <label for="project">Project</label>
        <Help text="The folder inside data/projects for this conversation and its images. Only modes with tools and project access can edit its files. Use letters, numbers, dots, dashes or underscores." />
        <DraftInput
          id="project"
          label="Project"
          list="projects"
          value={project}
          validate={projectName}
          commit={setProject}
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
          try {
            await navigator.clipboard.writeText(location);
          } catch {
            window.prompt("Copy this project path", location);
            return;
          }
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
      <div class="field" hidden={choice.external}>
        <label for="preset">Memory preset</label>
        <Help text="VRAM means dedicated graphics memory. Hybrid presets also need system RAM and an SSD. RAM presets target shared memory. These are budgets, not hard GPU limits or download sizes. B means billions of model parameters." />
        <select
          id="preset"
          value={knownPreset ? preset : ""}
          onChange={(e) =>
            select(e.target.value, profile(profiles[e.target.value]))
          }
        >
          {!knownPreset && <option value="">Custom</option>}
          <optgroup label="Dedicated GPU + system RAM">
            {Object.entries(info.presets)
              .filter(([, p]) => p.vram)
              .map(([k, p]) => (
                <option key={k} value={k}>
                  {p.vram} GiB VRAM · {p.label}
                </option>
              ))}
          </optgroup>
          <optgroup label="Shared memory">
            {Object.entries(info.presets)
              .filter(([, p]) => !p.vram)
              .sort(([, a], [, b]) => (a.memory ?? 48) - (b.memory ?? 48))
              .map(([k, p]) => (
                <option key={k} value={k}>
                  {p.memory || 48} GiB RAM · {p.label}
                </option>
              ))}
          </optgroup>
          {Object.keys(info.custom).length > 0 && (
            <optgroup label="Saved presets">
              {Object.keys(info.custom).map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
            </optgroup>
          )}
        </select>
      </div>
      {card && (
        <div id="modelCard">
          {card.description}{" "}
          <a
            href={"https://huggingface.co/" + card.repo}
            target="_blank"
            rel="noopener noreferrer"
          >
            Model card <ExternalLink />
          </a>
        </div>
      )}
      <div class="field">
        <label for="file">{operation ? "Next model" : "Model"}</label>
        <Help text="Choose a model for the next task. Send your first prompt to download it or install it in Manage models. One local model loads at a time and unloads when the task ends. External API uses another server." />
        <select
          id="file"
          title={choice.external ? choice.name : options.file}
          value={
            externalApi ? "external-api" : endpoint ? "endpoint" : options.file
          }
          onChange={(e) => chooseFile(e.target.value)}
        >
          {endpoint && <option value="endpoint">Configured server</option>}
          <option value="external-api">External API</option>
          {files.map((k) => (
            <option key={k} value={k}>
              {(info.models.includes(k)
                ? ""
                : info.transfer?.model === k
                  ? info.status + ": "
                  : info.unfinished.includes(k)
                    ? "Incomplete: "
                    : "Not installed: ") + modelName(k)}
            </option>
          ))}
        </select>
      </div>
      {endpoint && (
        <p class="api-note">
          The server selects the model. Only request settings apply.
        </p>
      )}
      {externalApi && (
        <ApiFields connection={externalApi} change={setExternalApi} />
      )}
      {!choice.external && (
        <div id="modelState">
          {info.recovery_required
            ? "Restart controller to recover"
            : info.session.missing ? "Missing · Restore to resume"
            : (choice.installed ? "Installed" : "Not installed") +
              " · " +
              choice.status}
        </div>
      )}
      <button
        id="manage"
        onClick={manage}
        disabled={blocked}
        hidden={choice.external}
      >
        <PackageOpen />
        Manage models
      </button>
      <h3>
        <ShieldCheck />
        Permissions
      </h3>
      {tools && card?.isolated && (
        <p class="riskNote">
          Uncensored model. Keep files and Internet off for a disposable
          workspace.
        </p>
      )}
      {(tools || images) && (
        <Toggle
          id="access"
          checked={permissions.access}
          onChange={permission("access")}
          label={tools ? "Project files" : "Project images"}
          help={
            tools
              ? "Tools can modify the selected folder. Off uses temporary storage and disables file attachments."
              : "Allow images to be saved in this project and sent with your prompt. Direct cannot browse the folder. In modes with tools, this switch grants project file access."
          }
        />
      )}
      {network && (
        <Toggle
          id="internet"
          checked={permissions.internet}
          onChange={permission("internet")}
          label={
            choice.external
              ? "Internet (required)"
              : tools
                ? "Internet"
                : "Vision download"
          }
          help={
            choice.external
              ? "Required to reach the external server. The worker and any tools will have network access."
              : tools
                ? "Tools may send project contents online. Off isolates the worker and prevents missing image adapters from downloading. Main model downloads and Web UI access are separate."
                : "Allow downloading a missing image adapter. Direct stays offline. In modes with tools, this switch grants Internet access."
          }
        />
      )}
      {!tools && !images && (
        <p class="api-note">Text only. No tools or vision adapter.</p>
      )}
      {choice.external && !permissions.internet && (
        <p class="riskNote">Enable Internet to use external inference.</p>
      )}
      <details>
        <summary>Advanced</summary>
        {[
          [
            "deadline_minutes",
            "Task deadline (min)",
            "Stops the whole task, including model loading but not the initial download. Leave blank for no deadline.",
          ],
          [
            "request_minutes",
            "Response timeout (min)",
            "Limits how long to wait without a response from the model per call. Leave blank for no timeout.",
          ],
        ].map(([key, label, hint]) => (
          <NumberField
            key={key}
            name={key}
            spec={[label, hint, 1, 10000000]}
            optional
            {...{ options, set }}
          />
        ))}
        {options.deadline_minutes || options.request_minutes ? (
          <p id="timeWarning" class="danger">
            <TriangleAlert /> Time limits can stop work before completion.
          </p>
        ) : null}
        <div class="field" hidden={!!externalApi}>
          <label for="engine">Inference engine</label>
          <Help text="The local engine uses the device selected at startup. External endpoint uses PARANOID_ENDPOINT. To enter your own URL, choose External API under Model." />
          <select
            id="engine"
            value={permissions.external ? "external" : "local"}
            onChange={(e) => {
              const external = e.target.value === "external";
              const error =
                mode === "harness" && budgetError(options, external);
              if (error) {
                e.target.value = permissions.external ? "external" : "local";
                return notify("Engine unchanged. " + error);
              }
              permission("external")(external);
            }}
          >
            <option value="local">
              llama.cpp ·{" "}
              {{ amd: "Vulkan", nvidia: "CUDA", cpu: "CPU" }[info.device]}
            </option>
            <option value="external" disabled={!info.external}>
              Server endpoint{" "}
              {info.external ? "(external)" : "(not configured)"}
            </option>
          </select>
        </div>
        {card?.thinking_levels && (
          <ThinkingDepth
            levels={card.thinking_levels}
            value={
              Object.hasOwn(card.thinking_levels, options.thinking)
                ? options.thinking
                : card.default_thinking
            }
            change={set}
          />
        )}
        {!choice.external && (
          <Toggle
            id="lazy"
            label="On-demand weights"
            checked={options.lazy}
            onChange={(v) => set("lazy", v)}
            help="Use memory mapping and read supported embedding rows from disk as needed. A fast SSD helps. This does not stream every weight or cap GPU use."
          />
        )}
        <div id="numbers">
          {task.settings.context < options.context && (
            <p class="api-note" id="imageContext">
              With images: {task.settings.context.toLocaleString("en-US")}{" "}
              context tokens.
            </p>
          )}
          {Object.entries(fields)
            .filter(([key]) => active(key))
            .map(([name, spec]) => (
              <NumberField key={name} {...{ name, spec, options, set }} />
            ))}
          {active("tool_limit") && (
            <>
              <NumberField
                {...{ options, set }}
                name="tool_limit"
                spec={[
                  "Tool call limit",
                  "Maximum command requests per task. The model can still answer after the last call. " +
                    unlimitedWarning,
                  1,
                ]}
                optional
              />
              {toolRetries.map((name) => (
                <NumberField
                  key={name}
                  optional
                  spec={retryFields[name]}
                  {...{ name, options, set }}
                />
              ))}
            </>
          )}
          {mode === "harness" && (
            <RetryLimits {...{ options, set, setOptions }} />
          )}
        </div>
        {card?.dflash && (
          <Toggle
            id="dflash"
            checked={options.dflash}
            onChange={(v) => set("dflash", v)}
            label="DFlash2"
            help="A companion model drafts several tokens at a time. Turn it off to reduce memory use or compare speed."
          />
        )}
        {!choice.external && card?.mtp !== false && (
          <Toggle
            id="mtp"
            checked={options.mtp}
            onChange={(v) => set("mtp", v)}
            label="Native MTP"
            help="Multi-token prediction can speed up replies by drafting several tokens at once. Turn it off unless both model and engine support it."
          />
        )}
        {mode === "harness" && (
          <SkillPicker
            api={api}
            value={options.skills}
            change={(ids) => set("skills", ids)}
          />
        )}
        <button id="savePreset" onClick={save} hidden={choice.external}>
          <Bookmark />
          Save preset
        </button>
        <div id="webAccess" class="check">
          <Network />
          {info.network_access
            ? "Web UI: all IPv4 addresses"
            : "Web UI: localhost only"}
          <Help
            text={
              info.network_access
                ? "HTTP is unencrypted. To return to local access, prefix your usual Compose startup command with PARANOID_BIND=127.0.0.1."
                : "For remote access, use an SSH tunnel. To share on a trusted network, prefix your usual Compose startup command with PARANOID_BIND=0.0.0.0. HTTP is unencrypted. Keep the private link secret."
            }
          />
        </div>
      </details>
      <button
        id="hostReview"
        onClick={openHost}
        disabled={blocked}
        hidden={choice.external || mode !== "harness"}
      >
        <Terminal />
        Host execution
      </button>
      </Fields>
    </aside>
  );
}
export function Library({
  api,
  info,
  blocked,
  options,
  refresh,
  selectFile,
  selection,
  start,
  installed,
  retry,
}) {
  const file = retry?.file.split("/").at(-1) || options.file;
  const unfinished = info.unfinished.includes(file);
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
    if (!e.dataTransfer) e.target.value = "";
    if (blocked)
      throw Error(
        "Wait for the current task to finish or stop it before uploading.",
      );
    const previous = selection();
    let model;
    for (const f of files) {
      report("Uploading " + f.name);
      const name = await api.upload(f);
      model ??= name;
    }
    const state = await refresh();
    const first = model.replace(
      /-\d{5}-of-(\d{5})\.gguf$/,
      "-00001-of-$1.gguf",
    );
    if (!state.models.includes(first))
      throw Error(
        "Model incomplete. Add the remaining GGUF parts, or remove the incomplete model and start again.",
      );
    if (info.session.missing) {
      if (!state.models.includes(options.file))
        throw Error("To resume this session, restore " + options.file);
    } else if (previous === selection()) selectFile(first, state);
    report("Installed");
  });
  return (
    <dialog
      id="models"
      aria-labelledby="libraryTitle"
      onClose={() => {
        if (tokenInput.current) tokenInput.current.value = "";
        report("");
      }}
    >
      <Close />
      <h2 id="libraryTitle">{retry ? "Retry download" : info.session.missing ? "Restore model" : "Model library"}</h2>
      {info.session.missing && <p>Download or upload the same GGUF to keep your saved settings.</p>}
      {info.active && (
        <p role="status">
          Close this window to see progress or stop the current task before
          installing another model.
        </p>
      )}
      {retry && (
        <div id="retryReason" role="alert">
          {retry.message}
          {retry.queued &&
            " The task did not start. Send it again after installation."}
          {retry.access && /^[\w.-]+\/[\w.-]+$/.test(retry.repo) && (
            <a
              href={"https://huggingface.co/" + retry.repo}
              target="_blank"
              rel="noopener noreferrer"
            >
              {" "}
              View model on Hugging Face
            </a>
          )}
        </div>
      )}
      <form
        class="download"
        method="post"
        onSubmit={guarded(async (e) => {
          const data = Object.fromEntries(new FormData(e.target));
          if (
            retry?.vision &&
            data.repo === retry.repo &&
            data.file === retry.file
          )
            data.vision = true;
          e.target.elements.token.value = "";
          await start("download", data);
        })}
      >
        <div class="hubAccess">
          <label for="token">
            {info.token_saved
              ? "Hugging Face token saved"
              : "Hugging Face token (optional)"}
          </label>
          <p id="tokenHint">
            {info.token_saved
              ? "Leave blank to reuse your saved token. Private or gated models require access from that account. Forget the token for anonymous downloads."
              : "Public models usually need no token. For private or gated models, paste a read token with access. Saved locally after a successful download."}
          </p>
          <input
            ref={tokenInput}
            type="password"
            name="token"
            id="token"
            aria-describedby="tokenHint"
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
          {info.token_present && (
            <button
              type="button"
              id="forgetToken"
              disabled={busy || blocked}
              onClick={guarded(async () => {
                if (
                  !confirm(
                    "Remove the saved Hugging Face token from this computer?",
                  )
                )
                  return;
                await api.request("forget-token", {});
                tokenInput.current.value = "";
                await refresh();
                report("Token removed. Downloads will use public access.");
              })}
            >
              <Trash2 /> Forget token
            </button>
          )}
        </div>
        <p id="notice" role="status">
          {notice}
        </p>
        <label>
          Hugging Face repository
          <Help text="The owner and repository name on huggingface.co, for example unsloth/Qwen4-35B-A3B-GGUF. The preset fills this in for you." />
          <input
            required
            id="repo"
            name="repo"
            defaultValue={retry?.repo ?? options.repo ?? ""}
          />
        </label>
        <label>
          File in repository
          <Help text="Use the exact GGUF filename with any subfolder. Enter the first file for a split model. Remaining parts and preset draft models download automatically." />
          <input
            required
            id="remote"
            name="file"
            readOnly={!!info.session.missing}
            defaultValue={retry?.file ?? (options.folder || "") + options.file}
          />
        </label>
        <button class="primary" id="download" disabled={busy || blocked}>
          <Download />
          {unfinished
            ? "Resume download"
            : retry
              ? "Retry download"
              : "Download"}
        </button>
      </form>
      <label id="drop" onDragOver={(e) => e.preventDefault()} onDrop={upload}>
        Drop GGUF files or browse (no token needed)
        <input
          type="file"
          id="gguf"
          multiple
          accept=".gguf"
          disabled={busy || blocked}
          onChange={upload}
        />
      </label>
      <button
        id="remove"
        disabled={
          busy ||
          blocked ||
          (!(installed && file === options.file) && !unfinished)
        }
        onClick={guarded(async () => {
          if (!confirm("Remove all shards of " + file + "?")) return;
          await api.request("remove", { file });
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
