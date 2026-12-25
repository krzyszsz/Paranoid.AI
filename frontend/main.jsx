import { render, Component } from "preact";
import { flushSync } from "preact/compat";
import {
  ScanEye,
  TriangleAlert,
  Play,
  SunMoon,
  SlidersHorizontal,
  Square,
  X,
} from "lucide-preact";
import {
  LocalApi,
  WorkspaceLink,
  Session,
  chooseModel,
  modelChoice,
  activity,
  modelCard,
  rememberWorkspace,
  restoreWorkspace,
  profile,
} from "./session.js";
import { Sidebar, Library, Host } from "./Settings.jsx";
import { Chat } from "./Chat.jsx";
import { taskSettings } from "./settings.js";

class Workspace extends Component {
  revision = 0;
  applied = 0;
  state = {
    dark: localStorage.dark !== "false",
    markdown: localStorage.markdown !== "false",
    error: "",
    connection: "",
    prompt: "",
    mode: "harness",
    attachments: [],
    parent: "",
    hostOpen: false,
    info: null,
    options: null,
    externalApi: null,
    project: "sandbox",
    permissions: { access: true, internet: true, external: false },
    visible: false,
    session: new Session(),
  };
  componentDidMount() {
    window.addEventListener("keydown", this.escape);
    this.setTheme(this.state.dark);
    window.addEventListener("storage", this.syncDisplay);
    window.addEventListener("pagehide", this.disconnect);
    window.addEventListener("pageshow", this.resume);
    this.poll();
    this.timer = setInterval(this.poll, 1100);
  }
  componentWillUnmount() {
    clearTimeout(this.noticeTimer);
    window.removeEventListener("keydown", this.escape);
    clearInterval(this.timer);
    window.removeEventListener("storage", this.syncDisplay);
    this.disconnect();
    window.removeEventListener("pagehide", this.disconnect);
    window.removeEventListener("pageshow", this.resume);
  }
  disconnect = () => {
    // Closing a tab does not reliably blur the focused settings field.
    // Flush its regular validation and commit before closing the socket.
    const field = document.activeElement;
    if (field?.matches("aside input")) flushSync(() => field.blur());
    this.link?.close();
  };
  escape = (e) => {
    if (
      e.key === "Escape" &&
      !document.querySelector("dialog[open], :popover-open")
    )
      this.setState({ visible: false });
  };
  resume = (e) => {
    if (e.persisted) this.link?.connect();
  };
  snapshot = () => {
    const {
      project,
      options,
      permissions,
      preset,
      session,
      prompt,
      mode,
      parent,
    } = this.state;
    return {
      project,
      options,
      permissions,
      preset,
      history: session.id,
      prompt,
      mode,
      parent,
      attachments: this.state.attachments,
    };
  };
  receive = ({ history, ...patch }, conflict) => {
    if (conflict)
      this.notify(
        "Settings changed in another tab. Your earlier edit was not applied.",
      );
    if (history !== undefined && history !== this.state.session.id)
      patch.session = new Session(history);
    this.setState(patch, patch.session ? this.poll : undefined);
  };
  componentDidUpdate(_, previous) {
    const state = this.state;
    if (
      state.options &&
      (previous.preset !== state.preset ||
        previous.mode !== state.mode ||
        previous.options?.file !== state.options.file ||
        previous.project !== state.project ||
        previous.permissions !== state.permissions ||
        previous.session.id !== state.session.id)
    ) {
      sessionStorage.setItem("paranoid.workspace", rememberWorkspace(state));
    }
  }
  syncDisplay = (event) => {
    if (event.storageArea !== localStorage) return;
    if (event.key === "dark") this.setTheme(event.newValue !== "false", false);
    if (event.key === "markdown")
      this.setState({ markdown: event.newValue !== "false" });
  };
  toggleMarkdown = () => {
    const markdown = !this.state.markdown;
    localStorage.markdown = markdown;
    this.setState({ markdown });
  };
  setTheme = (dark, persist = true) => {
    document.documentElement.classList.toggle("dark", dark);
    if (persist) localStorage.dark = dark;
    this.setState({ dark });
  };
  act = (fn) => async (e) => {
    this.setState({ error: "", validationError: "" });
    try {
      await fn(e);
    } catch (err) {
      this.setState({ error: err.message });
    }
  };
  refresh = async () => {
    // A slow pre-submit poll must not reopen the task slot or rewind progress.
    const revision = ++this.revision;
    let info;
    try {
      info = await this.props.api.request("info");
    } catch (error) {
      if (revision < this.applied) return this.state.info;
      throw error;
    }
    if (revision < this.applied) return this.state.info;
    this.applied = revision;
    let initial = {};
    if (!this.state.options) {
      let saved;
      try {
        saved = JSON.parse(sessionStorage.getItem("paranoid.workspace"));
      } catch {
        sessionStorage.removeItem("paranoid.workspace");
      }
      initial = restoreWorkspace(info, saved);
    }
    if (
      !this.link?.connected &&
      this.latest !== undefined &&
      info.latest &&
      info.latest !== this.latest &&
      info.latest !== this.state.session.id
    ) {
      initial.session = new Session(info.latest);
      initial.parent = "";
    }
    this.latest = info.latest;
    this.setState({ info, connection: "", ...initial }, () => {
      if (!this.link) {
        this.link = new WorkspaceLink(
          this.props.api.key,
          this.snapshot,
          this.receive,
        );
        this.link.connect();
      }
      const issue = info.download_issue;
      if (
        issue?.access &&
        !info.active &&
        issue.id === info.latest &&
        issue.id !== sessionStorage.getItem("paranoid.accessIssue") &&
        !document.querySelector("dialog[open]")
      ) {
        sessionStorage.setItem("paranoid.accessIssue", issue.id);
        this.retryDownload();
      }
    });
    if (this.install && !info.active) {
      const { id, file, previous, source } = this.install;
      this.install = null;
      if (
        id === info.latest &&
        info.status === "Finished" &&
        info.models.includes(file) &&
        file !== this.state.options.file &&
        previous === this.selection()
      )
        this.selectFile(file, info, source);
    }
    return info;
  };
  poll = async () => {
    if (this.pending) {
      this.again = true;
      return;
    }
    this.pending = true;
    try {
      const info = await this.refresh();
      const { session } = this.state;
      if (
        session.id &&
        info.history.includes(session.id) &&
        !session.complete
      ) {
        await session.read(this.props.api);
        session.complete = info.active !== session.id;
        if (this.state.session === session) this.setState({ session });
      }
    } catch (err) {
      this.setState({ connection: err.message });
    } finally {
      this.pending = false;
      if (this.again) {
        this.again = false;
        this.poll();
      }
    }
  };
  open = (id) => {
    this.link?.send({ history: id, parent: "" });
    this.setState(
      { session: new Session(id), parent: "", error: "" },
      this.poll,
    );
  };
  selection = () => {
    return JSON.stringify([this.currentSelection(), !!this.state.externalApi]);
  };
  start = async (route, data) => {
    if (this.launching || this.blocked())
      throw Error("Wait for the current operation to finish.");
    const previous = this.selection();
    const keepConversation = route === "download" && !!this.state.parent;
    this.launching = true;
    this.setState({ submitting: true });
    let result;
    try {
      result = await this.props.api.request(
        route,
        keepConversation ? { ...data, keep_conversation: true } : data,
      );
    } finally {
      this.launching = false;
      this.setState({ submitting: false }, this.poll);
    }
    if (route === "download") {
      this.install = {
        id: result.id,
        file: data.file.split("/").at(-1),
        source: {
          repo: data.repo,
          folder: data.file.slice(0, data.file.lastIndexOf("/") + 1),
        },
        previous,
      };
    }
    document.querySelector("#models")?.close();
    this.setState({ visible: false });
    if (route === "import") this.open(result.id);
    else {
      this.latest = result.id;
      this.applied = ++this.revision;
      this.setState(({ info }) => ({
        ...(!keepConversation && {
          session: new Session(result.id),
          parent: "",
        }),
        info: {
          ...info,
          active: result.id,
          latest: result.id,
          status: "Starting",
          error: "",
          stats: null,
          transfer: null,
          model_phase: "idle",
          can_pause: false,
        },
      }));
    }
  };
  blocked = () => {
    const { info, connection, submitting } = this.state;
    return !!(
      submitting ||
      connection ||
      info.active ||
      info.uploading ||
      info.recovery_required
    );
  };
  control = (action, id) =>
    this.act(async () => {
      if (!id || this.state.info.active !== id) return;
      // Stop may supersede a pending pause/resume. Late replies belong to
      // their original task and cannot unlock or report on its successor.
      const pending = this.command;
      if (
        pending?.id === id &&
        (action !== "stop" || pending.action === "stop")
      )
        return;
      const command = (this.command = { id, action });
      this.setState({ command });
      try {
        await this.props.api.request(action, { id });
        if (this.command !== command || this.state.info.active !== id) return;
        this.applied = ++this.revision;
        await this.refresh();
      } catch (error) {
        if (this.command === command && this.state.info.active === id)
          throw error;
      } finally {
        if (this.command === command) {
          this.command = null;
          this.setState({ command: null }, this.poll);
        }
      }
    });
  manage = () => this.showLibrary(null);
  retryDownload = () => this.showLibrary(this.state.info.download_issue);
  showLibrary = (retry) =>
    this.setState({ retry }, () => {
      const library = document.querySelector("#models");
      library.showModal();
      if (retry?.access) library.querySelector("#token").focus();
    });
  selectFile = (file, info, source) => {
    const [preset, options] = chooseModel(
      { ...info.presets, ...info.custom },
      this.state.options,
      file,
    );
    this.select(
      preset,
      !preset && source ? { ...options, ...source } : options,
      this.currentSelection(),
    );
  };
  select = (preset, options, base = null) => {
    const isolated = modelCard(this.state.info, options.file)?.isolated;
    this.setState(
      ({ permissions }) => ({
        preset,
        options,
        error: "",
        validationError: "",
        externalApi: null,
        apiOptions: null,
        apiPermissions: null,
        permissions: isolated
          ? { external: false, access: false, internet: false }
          : { ...permissions, external: false },
      }),
      () => this.shareSelection(base),
    );
  };
  // A switch replaces the whole selection. Edits (including a late save)
  // only apply if the server still has the preset they were made against.
  currentSelection = () => {
    const { preset, options, permissions } = this.state;
    return { preset, options, permissions };
  };
  shareSelection = (base) =>
    this.link?.send({ ...this.currentSelection(), base });
  editSelection = (key) => (value) => {
    const base = this.currentSelection();
    this.setState(
      (s) => ({ [key]: typeof value === "function" ? value(s[key]) : value }),
      () => this.shareSelection(base),
    );
  };
  setExternalApi = (externalApi) =>
    this.setState(({ apiOptions, apiPermissions, options, permissions }) => ({
      externalApi,
      // API credentials, sampling and permission edits stay in this tab.
      apiOptions: apiOptions ?? { ...profile(options), budget: 0, critical: 0 },
      apiPermissions: apiPermissions ?? { ...permissions, external: true },
      error: "",
    }));
  editProfile = (key, apiKey) =>
    this.state.externalApi
      ? (fn) => this.setState((state) => ({ [apiKey]: fn(state[apiKey]) }))
      : this.editSelection(key);
  notify = (notice, field) => {
    clearTimeout(this.noticeTimer);
    const below = field?.getBoundingClientRect().top < window.innerHeight / 2;
    this.setState({ notice, below, validationError: "" });
    if (notice)
      this.noticeTimer = setTimeout(() => this.setState({ notice: "" }), 6000);
  };
  // Blur precedes click: never silently run or save the restored value
  // when that same click was the user's attempt to submit an invalid edit.
  checkDraft = (e) => {
    this.rejected =
      document.activeElement?.matches('aside input[aria-invalid="true"]') &&
      e.target.closest("#send, #savePreset, #hostReview");
  };
  checkAction = (e) => {
    if (this.rejected && this.rejected.contains(e.target)) {
      e.stopPropagation();
      if (this.rejected.id === "send")
        this.setState({ validationError: this.state.notice, notice: "" });
    }
    this.rejected = null;
  };
  share = (keys) =>
    this.link?.send(
      Object.fromEntries(keys.map((key) => [key, this.state[key]])),
    );
  writeDraft = (edit) =>
    this.setState(edit, () => this.link?.writeDraft(this.state));
  set = (key) => (value) =>
    this.setState(
      (s) => ({
        [key]: typeof value === "function" ? value(s[key]) : value,
      }),
      () => this.share([key]),
    );
  render({ api }, state) {
    const { info, dark, visible, connection } = state;
    // A CLI task may omit default options. Keep the exact wire snapshot
    // for conflict detection and only supply defaults to the editor.
    const options = state.options && profile(state.options);
    const editor = {
      options: state.apiOptions ?? options,
      permissions: state.apiPermissions ?? state.permissions,
    };
    const status = connection ? "Offline" : info?.status || "Connecting";
    const command = state.command?.id === info?.active && state.command?.action;
    const props = {
      ...state,
      error: state.validationError || state.error,
      ...editor,
      task: info && taskSettings({ ...state, ...editor }),
      selection: this.selection,
      notify: this.notify,
      choice:
        info &&
        modelChoice(info, options, state.externalApi, state.permissions),
      operation: info && activity(info),
      blocked: info && this.blocked(),
      control: (action) => this.control(action, info.active),
      controlling: !!command,
      stopping: command === "stop" || info?.status === "Stopping",
      api,
      act: this.act,
      manage: this.manage,
      retryDownload: this.retryDownload,
      start: this.start,
    };
    return (
      <>
        <header>
          <strong>
            <ScanEye />
            <span>
              Paranoid<em>.AI</em>
            </span>
          </strong>
          <span id="status" role="status" data-status={status}>
            {status}
          </span>
          {info?.active && visible && (
            <button
              id="stopDrawer"
              title="Stop task"
              disabled={props.stopping}
              onClick={props.control("stop")}
            >
              <Square />
            </button>
          )}
          <a
            id="watch"
            href="/watch/"
            target="_blank"
            rel="noopener"
            title="Watch walkthrough"
            aria-label="Watch walkthrough"
          >
            <Play />
          </a>
          <button
            id="theme"
            title="Switch theme"
            onClick={() => this.setTheme(!dark)}
          >
            <SunMoon />
          </button>
          <button
            id="settings"
            title="Settings"
            aria-expanded={visible}
            onClick={() => this.setState({ visible: !visible })}
          >
            {visible ? <X /> : <SlidersHorizontal />}
          </button>
        </header>
        {info ? (
          <main
            onPointerDownCapture={this.checkDraft}
            onClickCapture={this.checkAction}
          >
            <Sidebar
              {...props}
              localOptions={options}
              setExternalApi={this.setExternalApi}
              refresh={this.refresh}
              setProject={this.set("project")}
              setPermissions={this.editProfile("permissions", "apiPermissions")}
              setOptions={this.editProfile("options", "apiOptions")}
              select={this.select}
              setPreset={this.editSelection("preset")}
              openHost={() =>
                this.setState({ hostOpen: { options, prompt: state.prompt } })
              }
            />
            <Chat
              {...props}
              toggleMarkdown={this.toggleMarkdown}
              open={this.open}
              writeDraft={this.writeDraft}
              resolveDraft={this.link?.resolveDraft}
              setMode={this.set("mode")}
              setParent={this.set("parent")}
            />
            <Library
              key={state.retry?.id || options.file}
              {...props}
              selectFile={this.selectFile}
              refresh={this.refresh}
              installed={info.models.includes(options.file)}
            />
            {state.notice && (
              <div
                id="settingNotice"
                class={state.below ? "below" : ""}
                role="status"
              >
                <TriangleAlert /> <span>{state.notice}</span>
              </div>
            )}
            {state.hostOpen && (
              <Host
                {...props}
                {...state.hostOpen}
                close={() => this.setState({ hostOpen: false })}
              />
            )}
          </main>
        ) : (
          <p role="alert">{connection}</p>
        )}
      </>
    );
  }
}
if (location.hash)
  sessionStorage.setItem("paranoid.session", location.hash.slice(1));
history.replaceState(null, "", location.pathname);
// A new private link in an existing tab changes only the fragment.
window.addEventListener("hashchange", () => {
  if (location.hash) location.reload();
});
render(
  <Workspace
    api={new LocalApi(sessionStorage.getItem("paranoid.session") || "")}
  />,
  document.body,
);
