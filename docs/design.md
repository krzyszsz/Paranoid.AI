# Paranoid.AI architecture

The local browser and CLI submit tasks to the same controller. Compose builds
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
  removes the fragment and uses the key in a request header. The in-container
  CLI reads a private file. Workers do not get either credential.
- With no credential, the controller downloads anonymously, including during
  first-run setup. A supplied or saved token is verified before use. A rejected
  token is not silently ignored. A new token replaces the previous one only
  after all files pass verification. The token stays in the data directory,
  outside model and project mounts. The browser receives its status, not the
  saved value. An access denial can reopen the same repository and filename
  without including credentials in the retry record.
- The controller admits one operation at a time. A fixed Docker name prevents
  managed inference from overlapping with a second launch, including the
  benchmark runner and host CLI. Cleanup uses the container ID created by the
  operation. Unrelated servers outside this convention are not managed.
- An ordinary task can change the selected project and send its contents
  online. With project access off, a temporary filesystem replaces the mount.
  Offline workers join only the internal Docker network. An external inference
  endpoint requires networking. Neither worker nor model sees the Docker socket,
  Hugging Face token, controller history or the full data directory.
- Host execution is a **separate Linux terminal program**, not a command
  listener. A user can type a task there or prepare it in the browser. The
  browser saves a private, single-use description under `data/host-requests`.
  The copied command pins its SHA-256 digest, not its contents. This checks
  for edits, not trustworthiness. The terminal rechecks the digest and
  ten-minute lifetime before claiming the file. Expired files are pruned on
  later requests. Only a non-root interactive terminal can grant access.
  The browser cannot choose the host working directory, supply a shell command
  to the launcher or turn on a persistent host mode. Once confirmed, the
  workflow runs as that account, with no filesystem sandbox.
  Inference stays in Docker on an ephemeral loopback port with a
  per-session API key. Each task gets a fresh transcript below
  `.agent_state/host-*` and separate `.paranoid-host-*.md` runbook names.
  Tool review and checks remain active, but do not provide containment.
  Never use this mode with untrusted inputs or weights.

## Code map

| Area | Responsibility |
|---|---|
| `frontend/main.jsx`, `session.js` | Workspace state, polling, authenticated API, transcript paging and export |
| `frontend/Chat.jsx`, `Settings.jsx` | Transcript, prompt, attachments, modes, model library and settings |
| `paranoid_ai/server.py`, `catalog.py` | Local API, job lifecycle, data directory, GGUF downloads and checksums |
| `paranoid_ai/runtime.py` | Validate settings, select a managed or external engine and launch a disposable worker |
| `paranoid_ai/handoff.py`, `host.py` | Prepare a one-task description and review it in a separate local terminal |
| `docker/install.Dockerfile` | Export the application, including the optional host CLI, without benchmark cases or development credentials |
| `feedback_agent/worker.py`, `cli.py` | Single user-message generation or full configured workflow |
| `feedback_agent/agent.py` | Per-run state, phase ordering and final outcome |
| `discovery.py`, `planning.py`, `implementation.py` | Research, alternatives, requirements, plan and execution |
| `step_review.py`, `completion.py`, `decisions.py` | Step and final review, bounded retries, compromise and approach decisions |
| `command_checks.py`, `tool_review.py`, `validation.py`, `evidence.py` | Preflight, model review, execution, progress and observed results |
| `prompts.py`, `contracts.py`, `response_repair.py` | Current question, exact protocol and contextual correction of malformed replies |
| `model_turns.py`, `context.py`, `conversation.py`, `compaction.py`, `runbook.py` | Model calls, budgets, durable transcript, active context and workflow memory |

The collaborators share one workflow instance. A request, a model claim, an
observed tool result and an accepted review are different kinds of evidence.
The harness controls status transitions; the model chooses solutions and repairs.
A new submission starts a new workflow. Within a reused project, historical
transcript entries can provide context but do not mark new work complete.
Browser imports are for viewing, not execution. Chat history and named presets
are controller files. The browser stores the theme locally and tracks the active
workspace and private session key in tab storage. A new session never restores
host consent or enables an external engine.

The runtime adapter deals with process startup and connectivity; the worker
speaks an OpenAI-compatible chat protocol. A managed GPU backend can change
without changing the analysis, review or repair protocol. The current CUDA and
WSL2 instructions are installation paths to verify, not hardware test results.

[Start Paranoid.AI](../README.md) · [Verification and measurement](measurement.md)
