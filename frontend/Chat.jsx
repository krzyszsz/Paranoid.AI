import { useMemo, useRef, useState, useLayoutEffect } from "preact/hooks";
import {
  Folders,
  ChevronDown,
  BookOpen,
  SquarePen,
  Download,
  Pause,
  Play,
  Upload,
  Paperclip,
  Zap,
  SquareTerminal,
  Layers,
  Square,
  ArrowUp,
  RefreshCw,
  Reply,
  LoaderCircle,
  TriangleAlert,
} from "lucide-preact";
import { Help } from "./Settings.jsx";
import { modeLabels, modelName, transcript } from "./session.js";
import { preview } from "./markdown.js";
import { Iris } from "./Iris.jsx";
import { RunStats } from "./RunStats.jsx";

function bytes(value) {
  if (value < 1024) return value + " B";
  const unit = value >= 2 ** 30 ? 3 : value >= 2 ** 20 ? 2 : 1;
  return (value / 1024 ** unit).toFixed(1) + ["", " KiB", " MiB", " GiB"][unit];
}

function DownloadProgress({ info, control, controlling, operation }) {
  const { file, total, received, paused, part, parts, queued } = info.transfer;
  const percent = total
    ? Math.min(100, Math.floor((100 * received) / total))
    : null;
  const label = paused ? "Resume download" : "Pause download";
  return (
    <div id="transfer" data-paused={paused}>
      <div>
        <div class="transfer-heading">
          <strong role="status" title={operation.file}>
            {operation.phase} {parts > 1 && "· " + part + "/" + parts} ·{" "}
            {operation.name}
          </strong>
          <span>{percent !== null && percent + "%"}</span>
        </div>
        <div
          class="track"
          role="progressbar"
          aria-label={file}
          aria-valuenow={percent ?? undefined}
          aria-valuemin="0"
          aria-valuemax="100"
        >
          <div style={{ width: (percent ?? 100) + "%" }} />
        </div>
        <div class="transfer-detail">
          <span title={file}>{modelName(file)}</span>
          {bytes(received)}
          {total ? " / " + bytes(total) : ""}
        </div>
        {queued && <small>Task queued · Starts after verification</small>}
      </div>
      <button
        id="pauseDownload"
        title={label}
        aria-label={label}
        disabled={controlling}
        onClick={control(paused ? "resume" : "pause")}
      >
        {paused ? <Play /> : <Pause />}
      </button>
    </div>
  );
}

function Message({ body, formatted }) {
  const html = useMemo(
    () => (formatted ? preview(body) : null),
    [body, formatted],
  );
  return html === null ? (
    <div class="source">{body}</div>
  ) : (
    <div class="markdown" dangerouslySetInnerHTML={{ __html: html }} />
  );
}
function Transcript({ text, id, markdown }) {
  const output = useRef(null),
    follow = useRef(true);
  const turns = useMemo(() => transcript(text), [text]);
  useLayoutEffect(() => {
    follow.current = true;
  }, [id]);
  useLayoutEffect(() => {
    if (follow.current) output.current.scrollTop = output.current.scrollHeight;
  }, [text, markdown]);
  return (
    <article
      ref={output}
      id="output"
      tabindex="0"
      onScroll={({ target: t }) => {
        follow.current = t.scrollHeight - t.scrollTop - t.clientHeight < 75;
      }}
    >
      {turns.map(({ title, body, fold, markdown: message }, i) =>
        fold ? (
          <details class="thinking" key={id + i}>
            <summary>{title}</summary>
            <div>{body}</div>
          </details>
        ) : (
          <div class="turn" key={id + i}>
            <b>{title}</b>
            <Message body={body} formatted={markdown && message} />
          </div>
        ),
      )}
    </article>
  );
}

export function Chat({
  dark,
  externalApi,
  markdown,
  toggleMarkdown,
  info,
  api,
  options,
  permissions,
  task,
  choice,
  operation,
  control,
  controlling,
  stopping,
  blocked,
  submitting,
  project,
  start,
  session,
  browse,
  open,
  act,
  error,
  connection,
  prompt,
  writeDraft,
  otherDraft,
  resolveDraft,
  manage,
  retryDownload,
  mode,
  setMode,
  parent,
  setParent,
}) {
  const [uploading, setUploading] = useState(false);
  const text = session.text;
  const missing = info.session.missing;
  const { external, needsInstall } = choice;
  const paused = info.status === "Paused";
  const pausing = info.status === "Pausing";
  const resume = paused || pausing;
  const stats =
    info.active && info.active === session.id ? info.stats : session.stats;
  const submit = act(async () => {
    if (blocked || uploading || otherDraft) return;
    if (!prompt.trim()) return document.querySelector("#prompt").focus();
    if (prompt.length > 262144) return;
    if (task.error) return;
    if (
      externalApi &&
      (!externalApi.base_url.trim() || !externalApi.model.trim())
    )
      throw Error("Enter the API base URL and model ID under Model.");
    if (needsInstall) return manage();
    await start("run", {
      ...task.settings,
      project,
      prompt,
      parent,
    });
    writeDraft((current) =>
      current.prompt === prompt && !current.otherDraft
        ? { prompt: "", attachments: [] }
        : null,
    );
  });
  const attach = act(async (e) => {
    const files =
      e.dataTransfer?.files || e.clipboardData?.files || e.target.files;
    if (!files?.length) return;
    e.preventDefault();
    if (blocked || uploading)
      throw Error(
        "Wait for the current operation to finish before attaching an image.",
      );
    if (!permissions.access || !project)
      throw Error("Attachments require a project with file access.");
    if (!task.images)
      throw Error(
        "This model has no vision adapter. Choose a vision preset first.",
      );
    setUploading(true);
    try {
      for (const file of files) {
        const name = await api.upload(file, project);
        writeDraft(({ prompt, attachments }) => ({
          prompt: prompt + " /project/" + name + " ",
          attachments: [...attachments, name],
        }));
      }
    } finally {
      setUploading(false);
      if (e.target.type === "file") e.target.value = "";
    }
  });
  const save = () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(
      new Blob([session.export()], { type: "application/json" }),
    );
    a.download = session.id + ".json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  return (
    <section>
      <nav>
        <button
          id="browseSessions"
          aria-label="Sessions"
          title={"Sessions: " + info.session.name}
          onClick={browse}
        >
          <Folders />
          <span>{info.session.name}</span>
          <ChevronDown />
        </button>
        <select
          id="history"
          disabled={missing}
          aria-label="Conversation"
          value={session.id}
          onChange={(e) => open(e.target.value)}
        >
          <option value="">New task</option>
          {info.history.map((id) => (
            <option key={id} value={id}>
              {info.titles[id] || id}
            </option>
          ))}
        </select>
        <button
          id="markdown"
          disabled={missing}
          aria-label="Markdown preview"
          aria-pressed={markdown}
          title={markdown ? "Show plain text" : "Show Markdown preview"}
          onClick={toggleMarkdown}
        >
          <BookOpen />
        </button>
        <button
          id="new"
          title="New task"
          disabled={missing || !!otherDraft}
          onClick={() => {
            open("");
            writeDraft({ prompt: "", attachments: [] });
            document.querySelector("#prompt").focus();
          }}
        >
          <SquarePen />
        </button>
        <button
          id="export"
          title="Export conversation"
          disabled={
            missing || !text || !session.complete || info.active === session.id
          }
          onClick={save}
        >
          <Download />
        </button>
        <button
          id="import"
          disabled={missing || blocked}
          title="Import conversation"
          onClick={() => document.querySelector("#archive").click()}
        >
          <Upload />
        </button>
        <input
          type="file"
          id="archive"
          accept=".json"
          hidden
          onChange={act(async (e) => {
            const file = e.target.files[0];
            e.target.value = "";
            if (!file) return;
            if (file.size > 32 * 1024 ** 2)
              throw Error("Conversation exceeds 32 MiB");
            let data;
            try {
              data = JSON.parse(await file.text());
            } catch {
              throw Error(
                "Choose a JSON conversation exported by Paranoid.AI.",
              );
            }
            if (
              data?.version !== 1 ||
              typeof data.text !== "string" ||
              !data.text.trim()
            )
              throw Error(
                "Choose a non-empty version 1 conversation exported by Paranoid.AI.",
              );
            await start("import", { version: 1, text: data.text });
          })}
        />
      </nav>
      {stats && !missing && (
        <RunStats
          key={session.id}
          data={stats}
          active={info.active === session.id}
          operation={operation}
        />
      )}
      <Transcript id={session.id} text={text} markdown={markdown} />
      {!session.id && (
        <div id="empty">
          <Iris dark={dark} />
          <h1>What are we building today?</h1>
        </div>
      )}
      <footer>
        {session.resumable && !info.active && !missing && (
          <button
            id="continue"
            aria-pressed={!!parent}
            title="Include earlier user requests and final answers in a new task for this project"
            onClick={() => {
              setParent(parent ? "" : session.id);
              document.querySelector("#prompt").focus();
            }}
          >
            <Reply />
            {parent ? "Including earlier turns" : "Follow up"}
          </button>
        )}
        {info.transfer && info.status !== "Stopping" ? (
          <DownloadProgress {...{ info, control, controlling, operation }} />
        ) : (
          (operation || submitting) && (
            <div id="working">
              <div role="status" title={operation?.file}>
                {paused ? <Pause /> : <LoaderCircle class="spin" />}
                <span>{operation?.phase || "Starting"}</span>
                {operation?.name && <strong>{operation.name}</strong>}
                {operation?.step && <span>{operation.step}</span>}
              </div>
              {info.can_pause && (
                <button
                  id="pauseTask"
                  aria-label={resume ? "Resume task" : "Pause task"}
                  title={
                    resume
                      ? "Resume task"
                      : "Pause between model calls. The model stays loaded and deadlines still apply."
                  }
                  disabled={controlling}
                  onClick={control(resume ? "resume-task" : "pause-task")}
                >
                  {resume ? <Play /> : <Pause />}
                </button>
              )}
            </div>
          )
        )}
        <div id="error" role="alert">
          {connection ||
            (prompt.length > 262144 &&
              "Draft too large to sync or send. Shorten it to 262,144 characters or use a project file.") ||
            error ||
            (!blocked && task.error) ||
            (info.recovery_required &&
              (info.error ||
                "Restart the controller to recover before running a task.")) ||
            (info.download_issue?.id !== info.latest && info.error) ||
            (info.download_issue && !info.active ? (
              <button
                id="retryDownload"
                title={info.download_issue.file}
                disabled={blocked}
                onClick={retryDownload}
              >
                <RefreshCw />{" "}
                {info.download_issue.access
                  ? "Check access and retry"
                  : "Retry download"}
              </button>
            ) : (
              info.error || info.warning
            ))}
        </div>
        {missing && !info.active && (
          <div id="restoreModel" role="status">
            <span>
              <strong>{choice.name} is missing.</strong> Restore it to resume,
              or open another session.
            </span>
            <button class="primary" disabled={blocked} onClick={manage}>
              <Download /> Restore model
            </button>
          </div>
        )}
        {otherDraft && !missing && (
          <div id="draftConflict">
            <span role="alert">
              <TriangleAlert /> Another tab edited this draft.
            </span>
            <button onClick={() => resolveDraft(true)}>Keep mine</button>
            <button onClick={() => resolveDraft(false)}>Use shared</button>
            <div class="sharedDraft" tabindex="0" aria-label="Shared draft">
              <strong>Shared draft: </strong>
              {otherDraft.prompt || <em>Empty</em>}
            </div>
          </div>
        )}
        <fieldset class="composer" disabled={missing && !info.active}>
          <textarea
            id="prompt"
            disabled={missing}
            aria-label="Prompt"
            placeholder={
              parent
                ? "What should change or happen next?"
                : "Ask a question or describe a task…"
            }
            rows="4"
            value={prompt}
            onInput={(e) => writeDraft({ prompt: e.target.value })}
            onDragOver={(e) => e.preventDefault()}
            onDrop={attach}
            onPaste={attach}
            onKeyDown={(e) => {
              if (
                (e.ctrlKey || e.metaKey) &&
                e.key === "Enter" &&
                !blocked &&
                !uploading
              )
                submit();
            }}
          />
          <div class="tools">
            <button
              title={
                !task.images
                  ? "Select a model with image support"
                  : !permissions.access
                    ? "Enable project image access first"
                    : "Attach project image"
              }
              id="attach"
              disabled={
                missing ||
                uploading ||
                !permissions.access ||
                !task.images ||
                blocked
              }
              onClick={() => document.querySelector("#image").click()}
            >
              <Paperclip />
            </button>
            <input
              type="file"
              id="image"
              accept="image/*"
              multiple
              hidden
              onChange={attach}
            />
            <div class="mode" role="radiogroup" aria-label="Mode">
              {[
                ["direct", Zap, "One response without tools"],
                [
                  "direct-tools",
                  SquareTerminal,
                  "Run Docker commands without review",
                ],
                ["harness", Layers, "Plan, check commands, review and repair"],
              ].map(([key, Icon, title]) => (
                <label key={key} title={title}>
                  <input
                    type="radio"
                    disabled={missing}
                    name="mode"
                    value={key}
                    checked={mode === key}
                    onChange={() => setMode(key)}
                  />
                  <Icon />
                  {modeLabels[key]}
                </label>
              ))}
            </div>
            <Help text="Direct gives one answer without tools. Direct + tools runs commands in Docker without review. Harness plans, checks commands before execution and reviews the results. Select Follow up to include earlier requests and answers." />
            {info.active ? (
              <button
                id="stop"
                title="Stop"
                disabled={stopping}
                onClick={control("stop")}
              >
                <Square />
              </button>
            ) : (
              <button
                id="send"
                title={needsInstall ? "Install model first" : "Run task"}
                disabled={
                  uploading ||
                  missing ||
                  blocked ||
                  !!otherDraft ||
                  !!task.error ||
                  prompt.length > 262144
                }
                onClick={submit}
              >
                {needsInstall ? <Download /> : <ArrowUp />}
              </button>
            )}
          </div>
        </fieldset>
        <div id="meta">
          <span id="modelLabel" title={external ? choice.name : options.file}>
            {operation ? "Next · " : ""}
            {choice.name}
            {options.mtp && !external ? " · MTP" : ""}
            {options.dflash && !external ? " · DFlash2" : ""}
            {!missing &&
              !external &&
              !operation &&
              !info.recovery_required &&
              " · " + choice.status}
          </span>
          <span id="modelConfig">
            {options.deadline_minutes || options.request_minutes ? (
              <span
                class="danger"
                title="A time limit is set. The task may stop before completion."
              >
                <TriangleAlert />
              </span>
            ) : null}
            {external
              ? "External"
              : (options.lazy ? "SSD · " : "") +
                Number(task.settings.context).toLocaleString("en-US") +
                " ctx"}
          </span>
        </div>
      </footer>
    </section>
  );
}
