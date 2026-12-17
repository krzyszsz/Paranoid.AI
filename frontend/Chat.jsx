import { useMemo, useRef, useState, useLayoutEffect } from "preact/hooks";
import {
  History,
  SquarePen,
  Download,
  Upload,
  Paperclip,
  Zap,
  Layers,
  Square,
  ArrowUp,
  RefreshCw,
} from "lucide-preact";
import { Help } from "./Settings.jsx";
import { modelName, transcript } from "./session.js";
import { Iris } from "./Iris.jsx";
import { RunStats } from "./RunStats.jsx";

function Message({ body }) {
  return body
    .split(/(\x60{3}[^\n]*\n[\s\S]*?\x60{3})/g)
    .map((text, i) =>
      i % 2 ? (
        <pre key={i}>{text.slice(text.indexOf("\n") + 1, -3).trimEnd()}</pre>
      ) : (
        text
      ),
    );
}
function Transcript({ text, id }) {
  const output = useRef(null),
    follow = useRef(true);
  const turns = useMemo(() => transcript(text), [text]);
  useLayoutEffect(() => {
    follow.current = true;
  }, [id]);
  useLayoutEffect(() => {
    if (follow.current) output.current.scrollTop = output.current.scrollHeight;
  }, [text]);
  return (
    <article
      ref={output}
      id="output"
      tabindex="0"
      onScroll={({ target: t }) => {
        follow.current = t.scrollHeight - t.scrollTop - t.clientHeight < 75;
      }}
    >
      {turns.map(({ title, body, fold }, i) =>
        fold ? (
          <details class="thinking" key={id + i}>
            <summary>{title}</summary>
            <div>{body}</div>
          </details>
        ) : (
          <div class="turn" key={id + i}>
            <b>{title}</b>
            <Message body={body} />
          </div>
        ),
      )}
    </article>
  );
}

export function Chat({
  dark,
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
}) {
  const [mode, setMode] = useState("direct");
  const [uploading, setUploading] = useState(false);
  const text = session.text;
  const stats =
    info.active && info.active === session.id ? info.stats : session.stats;
  const submit = act(async () => {
    if (!prompt.trim()) return document.querySelector("#prompt").focus();
    if (!info.models.includes(options.file) && !permissions.external)
      return manage();
    await start("run", { ...options, ...permissions, mode, project, prompt });
    write("");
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
        write((p) => p + " /project/" + name + " ");
      }
    } finally {
      setUploading(false);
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
          id="new"
          title="New task"
          onClick={() => {
            open("");
            write("");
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
      <Transcript id={session.id} text={text} />
      {!session.id && (
        <div id="empty">
          <Iris dark={dark} />
          <h1>What are we building today?</h1>
        </div>
      )}
      <footer>
        <div id="error" role="alert">
          {connection ||
            error ||
            (info.download_issue ? (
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
            placeholder="Ask a question or describe a task…"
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
            <Help text="Direct is fast: one answer from your prompt, without tools. Harness takes longer: it plans, acts, tests, challenges and repairs. Each submission starts a new task." />
            {info.active ? (
              <button
                id="stop"
                title="Stop"
                onClick={act(() => api.request("stop", {}))}
              >
                <Square />
              </button>
            ) : (
              <button
                id="send"
                title="Run task"
                disabled={uploading}
                onClick={submit}
              >
                <ArrowUp />
              </button>
            )}
          </div>
        </div>
        <div id="meta">
          <span id="modelLabel">
            {permissions.external ? "External engine" : modelName(options.file)}
            {!permissions.external &&
            !info.models.includes(options.file) &&
            info.status !== "Downloading"
              ? " · Not installed"
              : ""}
            {options.mtp && !permissions.external ? " · MTP" : ""}
          </span>
          <span id="modelConfig">
            {permissions.external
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
