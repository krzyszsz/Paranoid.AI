import { useEffect, useRef, useState } from "preact/hooks";
import {
  Check,
  LoaderCircle,
  Pencil,
  Plus,
  Search,
  Trash2,
  X,
} from "lucide-preact";

export function Sessions({ api, current, blocked, change, close, revision }) {
  const dialog = useRef(null);
  const [items, setItems] = useState([]);
  const [query, setQuery] = useState("");
  const [edit, setEdit] = useState(null);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("Loading sessions");
  const load = async () => setItems(await api.request("sessions"));
  const perform = async (label, fn) => {
    setBusy(label);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e.message);
      setBusy("");
    }
  };
  const refresh = () =>
    perform("Loading sessions", async () => {
      await load();
      setBusy("");
    });
  useEffect(() => {
    dialog.current.showModal();
  }, []);
  useEffect(() => {
    if (!edit) refresh();
  }, [revision]);
  useEffect(() => {
    if (!busy) return;
    const timeout = setTimeout(() => {
      setError(
        "The controller has not confirmed the change. Close this window and check the active session before retrying.",
      );
      setBusy("");
    }, 20000);
    return () => clearTimeout(timeout);
  }, [busy]);
  const start = (kind, item) => {
    setName(item?.name ?? "");
    setEdit(kind ? { kind, item } : null);
    setError("");
    if (!kind) refresh();
  };
  const save = (event) => {
    event.preventDefault();
    if (busy || blocked) return;
    const { kind, item } = edit;
    perform(kind === "delete" ? "Deleting" : "Saving", async () => {
      const result = await change(kind, {
        id: item?.id,
        name,
        confirm: item?.name,
      });
      if (kind === "new") return;
      setEdit(null);
      setQuery("");
      await load();
      if (result.warning) setError(result.warning);
      setBusy("");
    });
  };
  const deleting = edit?.kind === "delete";
  const matches = items.filter((s) =>
    s.name.toLowerCase().includes(query.trim().toLowerCase()),
  );
  return (
    <dialog
      id="sessions"
      ref={dialog}
      aria-labelledby="sessionsTitle"
      onClose={close}
    >
      <div class="sessionRow">
        <h2 id="sessionsTitle">Sessions</h2>
        <button title="Close" onClick={close}>
          <X />
        </button>
      </div>
      <p>One session is active across all tabs and the CLI.</p>
      {error && (
        <div role="alert">
          {error} {!edit && <button onClick={refresh}>Refresh</button>}
        </div>
      )}
      {busy ? (
        <div class="sessionRow" role="status">
          <LoaderCircle class="spin" /> {busy}…
        </div>
      ) : edit ? (
        <form onSubmit={save}>
          {deleting ? (
            <p>
              Delete <strong>{name}</strong> and its task history? This cannot
              be undone. Project files and models stay on disk.
            </p>
          ) : (
            <label>
              {edit.kind === "new" ? "New session name" : "Rename session"}
              <input
                id="sessionName"
                required
                autofocus
                maxLength={80}
                autoComplete="off"
                value={name}
                onInput={(e) => setName(e.target.value)}
              />
            </label>
          )}
          <div class="sessionRow">
            <button type="button" onClick={() => start(null)}>
              Cancel
            </button>
            <button
              class={deleting ? "deleteSession" : "primary"}
              disabled={blocked || !name.trim()}
              type="submit"
            >
              {deleting
                ? "Delete session"
                : edit.kind === "new"
                  ? "Create session"
                  : "Save name"}
            </button>
          </div>
        </form>
      ) : (
        <>
          <div class="sessionRow">
            <label class="findSession">
              <Search />
              <input
                type="search"
                aria-label="Find session"
                placeholder="Find session"
                value={query}
                onInput={(e) => setQuery(e.target.value)}
              />
            </label>
            <button
              id="newSession"
              class="primary"
              disabled={blocked}
              onClick={() => start("new")}
            >
              <Plus /> New
            </button>
          </div>
          {!matches.length && <p>No matching sessions.</p>}
          {matches.map((item) => {
            const active = item.id === current.id;
            return (
              <div class="sessionRow sessionItem" key={item.id}>
                <button
                  class="openSession"
                  title={item.name}
                  disabled={blocked || active}
                  aria-current={active ? "true" : undefined}
                  onClick={() =>
                    perform("Opening session", () =>
                      change("open", { id: item.id }),
                    )
                  }
                >
                  <span>
                    <strong>{item.name}</strong>
                    <small title={item.file}>
                      {item.count} {item.count === 1 ? "task" : "tasks"} ·{" "}
                      {item.project || "sandbox"}
                    </small>
                  </span>
                  {active && <Check />}
                </button>
                <button
                  title="Rename session"
                  disabled={blocked}
                  onClick={() => start("rename", item)}
                >
                  <Pencil />
                </button>
                {!active && (
                  <button
                    title="Delete session"
                    disabled={blocked}
                    onClick={() => start("delete", item)}
                  >
                    <Trash2 />
                  </button>
                )}
              </div>
            );
          })}
        </>
      )}
      {blocked && !busy && (
        <p role="status">
          Finish or stop the current operation to change sessions.
        </p>
      )}
    </dialog>
  );
}
