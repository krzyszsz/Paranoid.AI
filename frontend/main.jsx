import { render, Component } from "preact";
import { ScanEye, Play, SunMoon, SlidersHorizontal } from "lucide-preact";
import { LocalApi, Session, profile, chooseModel } from "./session.js";
import { Sidebar, Library, Host } from "./Settings.jsx";
import { Chat } from "./Chat.jsx";

class Workspace extends Component {
  state = {
    dark: localStorage.dark !== "false",
    error: "",
    connection: "",
    prompt: "",
    hostOpen: false,
    info: null,
    options: null,
    project: "sandbox",
    permissions: { access: true, internet: true, external: false },
    visible: false,
    session: new Session(),
  };
  componentDidMount() {
    this.setTheme(this.state.dark);
    this.poll();
    this.timer = setInterval(this.poll, 1100);
  }
  componentWillUnmount() {
    clearInterval(this.timer);
  }
  setTheme = (dark) => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.dark = dark;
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
    const initial = {};
    if (!this.state.options) {
      const profiles = { ...info.presets, ...info.custom };
      const preset = Object.hasOwn(profiles, info.default)
        ? info.default
        : "48";
      initial.options = profile(profiles[preset]);
      initial.preset = preset;
      initial.session = new Session(info.active);
    }
    this.setState({ info, connection: "", ...initial }, () => {
      if (initial.options && info.prompt_for_token) this.manage();
    });
    if (
      this.install &&
      info.history.includes(this.install.id) &&
      !info.active
    ) {
      const { file, previous } = this.install;
      this.install = null;
      if (
        info.status === "Finished" &&
        info.models.includes(file) &&
        this.state.options?.file === previous &&
        file !== previous
      )
        this.selectFile(file, info);
    }
    return info;
  };
  poll = async () => {
    if (this.pending) return;
    this.pending = true;
    try {
      const info = await this.refresh();
      const { session } = this.state;
      if (session.id && (session.id === info.active || !session.complete)) {
        await session.read(this.props.api);
        session.complete = info.active !== session.id;
        if (this.state.session === session) this.setState({ session });
      }
    } catch (err) {
      this.setState({ connection: err.message });
    } finally {
      this.pending = false;
    }
  };
  open = (id) => {
    this.setState({ session: new Session(id), error: "" }, this.poll);
  };
  start = async (route, data) => {
    const result = await this.props.api.request(route, data);
    if (route === "download") {
      this.install = {
        id: result.id,
        file: data.file.split("/").at(-1),
        previous: this.state.options.file,
      };
    }
    document.querySelector("#models").close();
    this.setState({ visible: false });
    this.open(result.id);
  };
  manage = () => {
    const library = document.querySelector("#models");
    library.showModal();
    library.querySelector("#token:required")?.focus();
  };
  selectFile = (file, info) => {
    const [preset, options] = chooseModel(
      { ...info.presets, ...info.custom },
      this.state.options,
      file,
    );
    this.setState({ preset, options });
  };
  set = (key) => (value) =>
    this.setState((s) => ({
      [key]: typeof value === "function" ? value(s[key]) : value,
    }));
  render({ api }, state) {
    const { info, dark, options, visible, connection } = state;
    const status = connection ? "Offline" : info?.status || "Connecting";
    const props = {
      ...state,
      api,
      act: this.act,
      manage: this.manage,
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
            <SlidersHorizontal />
          </button>
        </header>
        {info ? (
          <main>
            <Sidebar
              {...props}
              refresh={this.refresh}
              setProject={this.set("project")}
              setPermissions={this.set("permissions")}
              setOptions={this.set("options")}
              setPreset={this.set("preset")}
              openHost={() => this.setState({ hostOpen: true })}
            />
            <Chat {...props} open={this.open} write={this.set("prompt")} />
            <Library
              key={options.file}
              {...props}
              selectFile={this.selectFile}
              refresh={this.refresh}
              installed={info.models.includes(options.file)}
            />
            {state.hostOpen && (
              <Host
                {...props}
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
render(
  <Workspace
    api={new LocalApi(sessionStorage.getItem("paranoid.session") || "")}
  />,
  document.body,
);
