import { useMemo, useRef, useState, useLayoutEffect } from "preact/hooks";
import {
  History,
  BookOpen,
  SquarePen,
  Download,
  Pause,
  Play,
  Upload,
  Paperclip,
  Zap,
  Layers,
  Square,
  ArrowUp,
  RefreshCw,
  Reply,
  LoaderCircle,
  TriangleAlert,
} from "lucide-preact";
import { Help } from "./Settings.jsx";
import { modelName, transcript } from "./session.js";
import { preview } from "./markdown.js";
import { Iris } from "./Iris.jsx";
import { RunStats } from "./RunStats.jsx";

function bytes(value) {
  if (value < 1024) return value + " B";
  const unit = value >= 2 ** 30 ? 3 : value >= 2 ** 20 ? 2 : 1;
  return (value / 1024 ** unit).toFixed(1) + ["", " KiB", " MiB", " GiB"][unit];
}

function DownloadProgress({ info, api, act }) {
  const { file, total, received, phase, paused, part, parts, queued } =
    info.transfer;
  const percent = total
    ? Math.min(100, Math.floor((100 * received) / total))
    : null;
  const label = paused ? "Resume download" : "Pause download";
  return (
    <div id="transfer" data-paused={paused}>
      <div>
        <div class="transfer-heading">
          <strong role="status">
            {paused ? "Paused" : phase} {parts > 1 && "· " + part + "/" + parts}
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
        onClick={act(() =>
          api.request(paused ? "resume" : "pause", { id: info.active }),
        )}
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
  project,
  start,
  session,
  open,
  act,
  error,
  connection,
  prompt,
  write,
  manage,
  retryDownload,
  mode,
  setMode,
  parent,
  setParent,
  attachments,
  setAttachments,
}) {
  const [uploading, setUploading] = useState(false);
  const [sending, setSending] = useState(false);
  const text = session.text;
  const external = permissions.external || !!externalApi;
  const missing = !external && !info.models.includes(options.file);
  const canInstall =
    Object.values(info.presets).some((p) => p.file === options.file) ||
    Object.values(info.custom).some(
      (p) =>
        p.file === options.file &&
        p.repo &&
        p.repo === options.repo &&
        (p.folder || "") === (options.folder || ""),
    );
  const stats =
    info.active && info.active === session.id ? info.stats : session.stats;
  const submit = act(async () => {
    if (!prompt.trim()) return document.querySelector("#prompt").focus();
    if (prompt.length > 262144) return;
    if (external && !permissions.internet)
      throw Error(
        "Enable Internet under Permissions to use external inference.",
      );
    if (
      externalApi &&
      (!externalApi.base_url.trim() || !externalApi.model.trim())
    )
      throw Error("Enter the API base URL and model ID under Model.");
    if (missing && !canInstall) return manage();
    if (sending) return;
    setSending(true);
    try {
      const files = attachments.filter((name) =>
        prompt.includes("/project/" + name),
      );
      await start("run", {
        ...options,
        ...permissions,
        ...(externalApi && { external: true, external_api: externalApi }),
        mode,
        project,
        prompt,
        parent,
        attachments: files,
      });
      setAttachments((current) =>
        current.filter((name) => !attachments.includes(name)),
      );
      write((p) => (p === prompt ? "" : p));
    } finally {
      setSending(false);
    }
  });
  const attach = act(async (e) => {
    const files =
      e.dataTransfer?.files || e.clipboardData?.files || e.target.files;
    if (!files?.length) return;
    e.preventDefault();
    if (!permissions.access || !project)
      throw Error("Attachments require a project with file access.");
    setUploading(true);
    try {
      for (const file of files) {
        const name = await api.upload(file, project);
        setAttachments((old) => [...old, name]);
        write((p) => p + " /project/" + name + " ");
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
        <History />
        <select
          id="history"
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
          onClick={() => {
            open("");
            write("");
            setAttachments([]);
            document.querySelector("#prompt").focus();
          }}
        >
          <SquarePen />
        </button>
        <button
          id="export"
          title="Export conversation"
          disabled={!text || !session.complete || info.active === session.id}
          onClick={save}
        >
          <Download />
        </button>
        <button
          id="import"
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
      {stats && (
        <RunStats
          key={session.id}
          data={stats}
          active={info.active === session.id}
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
        {session.resumable && !info.active && (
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
          <DownloadProgress info={info} api={api} act={act} />
        ) : (
          info.active && (
            <div id="working" role="status">
              <LoaderCircle />
              {info.status === "Stopping"
                ? "Stopping"
                : info.status === "Downloading"
                  ? "Downloading model"
                  : stats?.live
                    ? stats.live.generated
                      ? "Generating"
                      : "Reading prompt"
                    : stats?.calls
                      ? "Working"
                      : "Starting task"}
            </div>
          )
        )}
        <div id="error" role="alert">
          {connection ||
            (prompt.length > 262144 &&
              "Draft too large to sync or send. Shorten it to 262,144 characters or use a project file.") ||
            error ||
            (info.download_issue?.id !== info.latest && info.error) ||
            (info.download_issue && !info.active ? (
              <button id="retryDownload" onClick={retryDownload}>
                <RefreshCw />{" "}
                {info.download_issue.access
                  ? "Check access and retry"
                  : "Retry download"}
              </button>
            ) : (
              info.error || info.warning
            ))}
        </div>
        <div class="composer">
          <textarea
            id="prompt"
            aria-label="Prompt"
            placeholder={
              parent
                ? "What should change or happen next?"
                : "Ask a question or describe a task…"
            }
            rows="4"
            value={prompt}
            onInput={(e) => write(e.target.value)}
            onDragOver={(e) => e.preventDefault()}
            onDrop={attach}
            onPaste={attach}
            onKeyDown={(e) => {
              if (
                (e.ctrlKey || e.metaKey) &&
                e.key === "Enter" &&
                !info.active &&
                !uploading
              )
                submit();
            }}
          />
          <div class="tools">
            <button
              title="Attach project image"
              id="attach"
              disabled={uploading || !permissions.access || !!info.active}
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
                ["direct", "Direct", Zap],
                ["harness", "Harness", Layers],
              ].map(([key, label, Icon]) => (
                <label
                  key={key}
                  title={
                    key === "direct"
                      ? "Fast · one response"
                      : "Thorough · review and repair"
                  }
                >
                  <input
                    type="radio"
                    name="mode"
                    value={key}
                    checked={mode === key}
                    onChange={() => setMode(key)}
                  />
                  <Icon />
                  {label}
                </label>
              ))}
            </div>
            <Help text="Direct gives one answer without tools. Harness plans, acts, tests and repairs. Select Follow up to include earlier requests and answers in a new task." />
            {info.active ? (
              <button
                id="stop"
                title="Stop"
                disabled={info.status === "Stopping"}
                onClick={act(() => api.request("stop", { id: info.active }))}
              >
                <Square />
              </button>
            ) : (
              <button
                id="send"
                title="Run task"
                disabled={uploading || sending || prompt.length > 262144}
                onClick={submit}
              >
                <ArrowUp />
              </button>
            )}
          </div>
        </div>
        <div id="meta">
          <span id="modelLabel">
            {external
              ? externalApi?.model || "External API"
              : modelName(options.file)}
            {missing && !info.transfer
              ? canInstall
                ? " · Downloads on first use"
                : " · Not installed"
              : ""}
            {options.mtp && !external ? " · MTP" : ""}
            {options.dflash && !external ? " · DFlash2" : ""}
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
                Number(options.context).toLocaleString("en-US") +
                " ctx"}
          </span>
        </div>
      </footer>
    </section>
  );
}
