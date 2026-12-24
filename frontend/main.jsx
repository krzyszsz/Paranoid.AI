import { render, Component } from "preact";
import {
  ScanEye,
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
  modelCard,
  rememberWorkspace,
  restoreWorkspace,
  profile,
} from "./session.js";
import { Sidebar, Library, Host } from "./Settings.jsx";
import { Chat } from "./Chat.jsx";

class Workspace extends Component {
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
    window.removeEventListener("keydown", this.escape);
    clearInterval(this.timer);
    window.removeEventListener("storage", this.syncDisplay);
    this.disconnect();
    window.removeEventListener("pagehide", this.disconnect);
    window.removeEventListener("pageshow", this.resume);
  }
  disconnect = () => this.link?.close();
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
  receive = ({ history, ...patch }) => {
    if (this.state.prompt.length > 262144) delete patch.prompt;
    if (history !== undefined && history !== this.state.session.id)
      patch.session = new Session(history);
    if (patch.options) patch.options = profile(patch.options);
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
    this.setState({ error: "" });
    try {
      await fn(e);
    } catch (err) {
      this.setState({ error: err.message });
    }
  };
  refresh = async () => {
    const info = await this.props.api.request("info");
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
        issue.id !== sessionStorage.getItem("paranoid.accessIssue") &&
        !document.querySelector("dialog[open]")
      ) {
        sessionStorage.setItem("paranoid.accessIssue", issue.id);
        this.retryDownload();
      }
    });
    if (
      this.install &&
      info.history.includes(this.install.id) &&
      !info.active
    ) {
      const { file, previous, source } = this.install;
      this.install = null;
      if (
        info.status === "Finished" &&
        info.models.includes(file) &&
        this.state.options?.file === previous &&
        file !== previous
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
  start = async (route, data) => {
    const result = await this.props.api.request(route, data);
    if (route === "download") {
      this.install = {
        id: result.id,
        file: data.file.split("/").at(-1),
        source: {
          repo: data.repo,
          folder: data.file.slice(0, data.file.lastIndexOf("/") + 1),
        },
        previous: this.state.options.file,
      };
    }
    document.querySelector("#models").close();
    this.setState({ visible: false });
    if (route === "import") this.open(result.id);
    else {
      this.latest = result.id;
      this.setState({ session: new Session(result.id), parent: "" }, this.poll);
    }
  };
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
    this.setState(
      {
        preset,
        options: !preset && source ? { ...options, ...source } : options,
        ...(modelCard(info, file)?.isolated
          ? { permissions: { external: false, access: false, internet: false } }
          : {}),
      },
      () => this.share(["preset", "options", "permissions"]),
    );
  };
  share = (keys) =>
    this.link?.send(
      Object.fromEntries(keys.map((key) => [key, this.state[key]])),
    );
  set = (key) => (value) =>
    this.setState(
      (s) => ({
        [key]: typeof value === "function" ? value(s[key]) : value,
      }),
      () => this.share([key]),
    );
  render({ api }, state) {
    const { info, dark, options, visible, connection } = state;
    const status = connection ? "Offline" : info?.status || "Connecting";
    const props = {
      ...state,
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
              disabled={status === "Stopping"}
              onClick={this.act(() => api.request("stop", { id: info.active }))}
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
          <main>
            <Sidebar
              {...props}
              setExternalApi={(externalApi) =>
                this.setState({ externalApi, error: "" })
              }
              refresh={this.refresh}
              setProject={this.set("project")}
              setPermissions={this.set("permissions")}
              setOptions={this.set("options")}
              setPreset={this.set("preset")}
              openHost={() =>
                this.setState({ hostOpen: { options, prompt: state.prompt } })
              }
            />
            <Chat
              {...props}
              toggleMarkdown={this.toggleMarkdown}
              open={this.open}
              write={this.set("prompt")}
              setMode={this.set("mode")}
              setParent={this.set("parent")}
              setAttachments={this.set("attachments")}
            />
            <Library
              key={state.retry?.id || options.file}
              {...props}
              selectFile={this.selectFile}
              refresh={this.refresh}
              installed={info.models.includes(options.file)}
            />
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
