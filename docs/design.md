# Paranoid.AI architecture

The browser and CLI submit tasks to the same controller. Compose prepares
three images but starts only the controller. No privileged Docker-in-Docker
daemon is needed. There is one user data directory and one Docker socket mount.

```text
Browser (Preact) or CLI
        | authenticated HTTP API (localhost by default)
        v
Controller  --------> model library, presets, history
        | Docker
        +--- inference server: read-only weights, GPU, one slot
        |           ^
        |           | private network
        +--- task worker: project OR scratch, optional Internet
```

## Deployment and trust

- The controller is trusted host software. Docker socket access effectively
  grants host administration. Compose publishes the controller to loopback
  by default. Only an explicit startup override, `PARANOID_BIND=0.0.0.0`,
  publishes on all IPv4 interfaces. The UI reports this setting; it cannot
  broaden its own network access. HTTP is unencrypted. The link
  carries a random session key in the fragment, not a query parameter. The UI
  removes the fragment and uses the key in a request header or authenticated
  WebSocket subprotocol. The socket also checks the browser origin. The in-container
  CLI reads a private file. Workers do not get either credential.
- An empty library is valid. Only an explicit installation or the first local
  prompt for a missing built-in or saved Hub model starts a download. The controller uses
  the catalogued source, not a repository supplied by the prompt. The same job
  owns installation and inference; pausing retains that slot. Stop cancels
  both. A restart never silently replays a queued prompt. Transfer offsets come
  from the saved file, not a browser. Invalid ranges and failed hashes allow
  one clean restart per part. Only verified files are renamed into place.
- With no credential, the controller downloads anonymously.
  A supplied or saved token is verified before use. A rejected
  token is not silently ignored. A new token replaces the previous one only
  after all files pass verification. The token stays in the data directory,
  outside model and project mounts. The browser receives its status, not the
  saved value. An access denial reopens the same repository and filename.
  The retry file (`data/.download.json`) holds only those two fields,
  the download ID and an optional vision flag. After a restart, setup offers a retry instead
  of silently starting an unrelated installation.
- The controller admits one operation at a time. A fixed Docker name prevents
  managed inference from overlapping with a second launch, including the
  benchmark runner and host CLI. Cleanup uses the container ID created by the
  operation. The runtime lock spans health checks, generation and teardown.
  Model state is reported independently of the editable selection. The server
  is marked loaded only after health checks and stops gracefully before removal.
  One controller holds the data directory lock. After a crash
  it uses the pending task ID and managed label to remove its orphaned
  containers and report the interruption without replaying the task.
  Failed cleanup keeps the task marker and blocks new runs until recovery.
  A concurrent removal counts as success only if Docker confirms the ID is gone.
  If a fixed name is still taken after a reboot, creation retries
  once after removing only an exited, app-labelled container by ID without
  force. Unrelated servers outside this convention are not managed.
- Direct sends one request and treats the reply as text. Direct + tools
  runs each well-formed command in Docker and returns its bounded output
  to the model. It uses history compaction but no plan, command verifier or
  progress reviewer. A malformed reply gets one format retry and never runs.
- A Direct + tools or Harness worker sees a task-specific, read-only directory for pause requests.
  It acknowledges the current pause number before waiting at a model call
  boundary. This keeps tool monitors independent and prevents an old acknowledgement
  from pausing a newer run. The job retains the server and its original deadline.
- An ordinary task can change the selected project and send its contents
  online. With project access off, a temporary filesystem replaces the mount.
  Offline workers join only the internal Docker network. An external inference
  endpoint requires networking. Neither worker nor model sees the Docker socket,
  Hugging Face token, controller history or the full data directory.
- Host execution is a **separate Linux terminal program**, not a command
  listener. A user can type a task there or prepare it in the browser. The
  browser saves a private, single-use description under `data/host-requests`.
  The copied command pins a SHA-256 digest covering the task, settings,
  approval mode, issue time and nonce. This checks
  for edits, not trustworthiness. The terminal rechecks the digest and
  ten-minute lifetime before claiming the file. Expired files are pruned on
  later requests. Only a non-root interactive terminal can grant access.
  The browser cannot choose the host working directory, supply a shell command
  to the launcher or turn on a persistent host mode. Once confirmed, the
  workflow runs as that account, with no filesystem sandbox. By default the
  terminal checks consent again immediately before each model command or
  file write. A grant for all remaining actions belongs to this agent only.
  Declining stops the task. Unattended mode requires a matching
  request and command-line flag. Neither mode mediates child processes.
  Inference stays in Docker on an ephemeral loopback port with a
  per-session API key mounted read-only from a temporary file, not passed in
  command arguments. The host copy is removed after startup. Each task gets a fresh transcript below
  `.agent_state/host-*` and separate `.paranoid-host-*.md` runbook names.
  Tool review and checks remain active, but do not provide containment.
  Never use this mode with untrusted inputs or weights.
- The worker samples the managed engine's active slot and reads completion
  timings and token counts from responses. A per-task tag separates numeric
  events and the final answer from transcript lines. The controller keeps live counters
  and saves a separate statistics file when a task ends. Imported text and
  model replies cannot supply run statistics. External endpoints receive
  no extra polling requests.

## Code map

| Area | Responsibility |
|---|---|
| `frontend/main.jsx`, `session.js`, `Sessions.jsx`, `paranoid_ai/sync.py`, `sessions.py` | Authenticated WebSocket, named sessions, transcript paging and export |
| `paranoid_ai/conversations.py`, `attachments.py` | Per-run results, role-preserving follow-ups and bounded image input |
| `frontend/Chat.jsx`, `Settings.jsx` | Transcript, prompt, attachments, modes, model library and settings |
| `feedback_agent/telemetry.py`, `paranoid_ai/stats.py`, `frontend/RunStats.jsx` | Engine measurements, per-task totals and live display |
| `paranoid_ai/server.py`, `presets.py`, `catalog.py`, `transfers.py` | Local API, job lifecycle, data directory, resumable GGUF downloads and checksums |
| `paranoid_ai/runtime.py` | Validate settings, select a managed or external engine and launch a disposable worker |
| `paranoid_ai/handoff.py`, `host.py` | Prepare a one-task description and review it in a separate local terminal |
| `docker/install.Dockerfile` | Export the application, including the optional host CLI, without benchmark cases or development credentials |
| `feedback_agent/worker.py`, `direct_tools.py`, `cli.py` | Single answer, direct terminal conversation or full Harness workflow |
| `feedback_agent/agent.py` | Per-run state, phase ordering and final outcome |
| `feedback_agent/skills.json`, `skills.py` | [Optional skills](skills.md), bounded selection and reference text |
| `discovery.py`, `planning.py`, `implementation.py` | Research, alternatives, requirements, plan and execution |
| `step_review.py`, `completion.py`, `decisions.py` | Step and final review, bounded retries, compromise and approach decisions |
| `command_checks.py`, `tool_review.py`, `validation.py`, `evidence.py` | Preflight, model review, execution, progress and observed results |
| `prompts.py`, `contracts.py`, `response_repair.py` | Current question, exact protocol and contextual correction of malformed replies |
| `model_turns.py`, `context.py`, `conversation.py`, `compaction.py`, `runbook.py` | Model calls, budgets, durable transcript, active context and workflow memory |

The collaborators share one workflow instance. A request, a model claim, an
observed tool result and an accepted review are different kinds of evidence.
The harness controls status transitions; the model chooses solutions and repairs.
A new submission starts a new workflow. Each worker writes a separate
transcript under `.agent_state/run-*/` and never loads an older transcript as
chat history. The latest non-host summary stays at `.agent_state/summary.json`.
Browser imports are for viewing, not execution. A follow-up is explicitly
linked to a saved result in the same project. It carries bounded user and
assistant turns, never a parsed display log or previous tool authorizations.
Explicit image references use the original uploads, not paths supplied by
models. The worker adds image bytes only when constructing the model request.

Before a Harness turn, the default compaction trigger is
`floor(0.8 * (context - next output limit - 64))` input tokens. The output
limit already includes thinking. A short review can therefore keep more
history than a large file delivery. The 64 tokens cover template overhead.
The count includes the pending instruction and the history visible to that
role, not the full audit log. Optional notes never force a summary.

Near the threshold, managed llama.cpp counts the rendered messages, including
images. The harness defers compaction when little besides the pinned request
can be reclaimed. A hard fit takes priority if there is history to compact.
The outgoing request is checked again and its generation limit reduced if
needed. If there is too little room to answer, the worker reports the limit
instead of silently shifting away the start. External endpoints use estimates;
their templates, tokenizers and actual limits may differ.

The controller stores each [session](setup.md#sessions) and its task IDs
in SQLite. One row is active. Renaming never changes the ID. Switching
changes the active row and rotates a separate edit token, so delayed edits
cannot cross a switch, even when returning to the same session. Task admission,
uploads, switching and CLI name resolution use the same controller lock.
Model work runs outside that lock. Closing a browser doesn't stop a task.

The shared draft, attachment references, mode, project and validated local
settings are restored before the browser enables editing. Each draft
edit names its predecessor, so typing never waits for an acknowledgement.
The controller accepts text and attachment references together only if the
predecessor is still current. On a conflict, the editing tab keeps its
version locally and shows the shared draft for comparison. Reconnecting
never resubmits commands. Polling retrieves per-ID logs and counters even
during reconnection. Neither host grants nor credentials are synced.
Closing the last tab resets external inference and isolated-model permissions.
These grants are never restored from disk. Confirmed session deletion commits
before transcript cleanup; interrupted file removal retries on startup.

The runtime adapter deals with process startup and connectivity; the worker
speaks an OpenAI-compatible chat protocol. A managed GPU backend can change
without changing the analysis, review or repair protocol. See the
[hardware notes](setup.md#hardware) for tested configurations.

[Start Paranoid.AI](../README.md) · [Verification and measurement](measurement.md)
