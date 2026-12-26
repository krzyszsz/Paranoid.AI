# Setup and troubleshooting

[Quick start](../README.md#quick-start) · [Downloads](#model-downloads) · [Scheduled jobs](#scheduled-jobs) · [Permissions](#access-and-isolation) · [Recovery](#troubleshooting)

## Hardware

Start with **Docker for Linux containers**. A working host GPU driver is
required for acceleration. You don't need to install a separate CUDA SDK,
Vulkan SDK or llama.cpp on the host.

### Linux

1. Install [Docker Engine](https://docs.docker.com/engine/install/) for your distribution,
   including **Buildx** and the [Compose plugin](https://docs.docker.com/compose/install/linux/).
   Use a current release with [BuildKit](https://docs.docker.com/build/buildkit/).
   Check `docker info`, `docker buildx version` and `docker compose version`.
   For a socket permission error see [Docker's post-install steps](https://docs.docker.com/engine/install/linux-postinstall/).
   Membership in the Docker group gives root-level privileges.
2. **AMD**: use your distribution's current kernel and firmware with the
   [AMD driver](https://www.amd.com/en/support/download/linux-drivers.html).
   Check `ls -l /dev/dri/renderD*`. The container supplies [Mesa Vulkan](https://docs.mesa3d.org/drivers/radv.html).
   If your GPU uses a different node, set `PARANOID_RENDER_NODE=/dev/dri/renderD129`
   (substitute its actual path). After building, check the default device with
   `docker run --rm --device=/dev/dri/renderD128 --entrypoint vulkaninfo paranoid-ai-engine --summary`.
   Look for the GPU, not just a software renderer.
3. **NVIDIA instead**: check `nvidia-smi` on the host. Install and configure
   the [NVIDIA Container Toolkit for Docker](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html#configuring-docker).
   Plan any daemon restart around running services. Verify with
   [NVIDIA's test](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/sample-workload.html):
   `docker run --rm --gpus all ubuntu nvidia-smi`.

### Windows

- **NVIDIA**: install or [update WSL2](https://learn.microsoft.com/en-us/windows/wsl/install)
  and the Windows GPU driver. Enable the [WSL2 backend and distro integration](https://docs.docker.com/desktop/features/wsl/)
  in Docker Desktop. Check [GPU passthrough](https://docs.docker.com/desktop/features/gpu/),
  then try the NVIDIA command from your Linux home directory in WSL.
  This installation path is not verified here.
- **AMD**: Docker Desktop's documented WSL2 GPU passthrough is for NVIDIA.
  The Linux render node used by our Vulkan image is not a supported Windows route.
  Use native Linux, CPU, or a separate [inference endpoint](#external-api).

### Start the app

Return to the [quick start](../README.md#quick-start). On NVIDIA, keep both
`-f` flags on subsequent starts. The override selects a pinned CUDA image
instead of compiling Vulkan. For CPU only, from the app directory use
`PARANOID_DEVICE=cpu PARANOID_PRESET=ultra-small-simple docker compose up --build`.
Keep your environment overrides on restart. Stop other model servers first.
Custom `PARANOID_ENGINE` images must support the managed server flags and
the chat input token counting endpoint.

## External API

Choose **Model → External API**. Enter the server's OpenAI-compatible Chat
Completions base URL, model ID and optional key. No local model is required.

Keep **Internet** on. The worker must be able to reach the server. For an
engine on the Docker host, try `http://host.docker.internal:8000/v1` and allow
connections from Docker. Use HTTPS for remote servers. Only use trusted
endpoints: they receive prompts, attached images and any project content
or command output included in the conversation. API credentials and settings
stay in the current tab. Changing API permissions doesn't grant access to local models.

For the CLI, pass a private JSON file to `--settings` as in [Scheduled jobs](#scheduled-jobs):

```json
{"mode":"harness","context":32768,"external_api":{"base_url":"https://server.example/v1","model":"team/coder","api_key":"YOUR_KEY"}}
```

Omit `api_key` for an open server. By default it becomes a Bearer token.
For a custom header, add `"header":"X-API-Key"` inside `external_api`; the
value is sent as entered. Keep keys outside project folders and version control.
Use `"mode":"direct"` for a single response. Direct + tools and Harness
require a model that can return JSON.

Existing `PARANOID_ENDPOINT` deployments can still select the configured server
under **Advanced → Inference engine** or use `"external":true` with the
`local-gguf` alias.

## Model downloads

Startup and preset selection do not download weights. The first prompt in the
browser or CLI installs a missing built-in or saved Hub model, verifies its files, then runs
the task. The worker's Internet setting does not control model installation.
Use **Manage models** for other repositories, uploads or early installation.

**Pause** keeps the prompt queued, even if you close a tab. **Resume** continues
the same job. **Stop** cancels the prompt but keeps partial files. After a stop,
error or application restart, resend the prompt or retry the download separately.
One job is shared by all tabs and the CLI. Download progress goes to stderr
when using `--answer-only` or `--settings`.

**Installed** means the weights are on disk. A local task loads one model, waits
for it to become ready and unloads it on exit. The activity indicator names
that model. Changing a preset or setting during a task affects the **next**
task, not a queued prompt. Stop a paused download to switch models after cleanup.

In Direct + tools and Harness, **Pause task** waits for a model-call boundary. It
doesn't interrupt a running command, release the model or extend a deadline.
**Resume task** continues the same run. For a different model, use **Stop**,
select the model and choose **Follow up** to include prior turns. Direct has
only one request, so it supports Stop and Follow up, not mid-request pause.

`PARANOID_PRESET` selects a default without fetching it. To explicitly preinstall
on startup, set `PARANOID_INSTALL` to a built-in preset ID. Or use a second terminal:

```bash
docker compose exec app python -m paranoid_ai --download --preset 48
```

Hugging Face downloads are checked against SHA-256 hashes. Local GGUF uploads
get a header check only. For a split model, drop all parts together. For a
manual Gemma or Glimmer import include the matching MTP or DFlash draft file.

**Smaller systems:** choose `ultra-small-simple` for fast, simple tasks on
Gemma 4 E4B. For 16 GiB of shared memory, `Gemma12` pairs Gemma 4 12B QAT
with its MTP drafter.

The Qwen4 `8`, `12` and `16` presets target dedicated GPU memory,
not total RAM. All three share one 4-bit download and need about 33 GB of
SSD space and 32 GiB of system RAM. Placement and speed depend on the backend;
these are targets, not hard VRAM caps. A larger context reserves more memory
even on short tasks. For longer projects use a preset that fits the available
memory, then adjust **Context** only if needed. [Sizing notes](measurement.md#memory-checks)

### When a download needs a token

Without a saved token, downloads start [anonymously](https://huggingface.co/docs/hub/en/rate-limits).
Private models require access. For [gated models](https://huggingface.co/docs/hub/en/models-gated),
first accept the terms or request approval on the model page. If access is
denied, the app reopens the download with your repository and filename filled in.
Paste a [read token](https://huggingface.co/settings/tokens) from the approved
account and retry.

After a successful download, the controller saves the token in a private
plaintext file, `data/.huggingface`. Leave the field blank to reuse it, enter a
replacement, or choose **Forget token** to return to anonymous downloads.
Local GGUF uploads and installed models never need a token.

On an access denial the CLI exits with the host path and expected token format.
Put the read token in `data/.huggingface` (`$PARANOID_DATA/.huggingface` with
custom storage), one line starting with `hf_` without quotes or `HF_TOKEN=`.
Restrict the file to your account (`chmod 600 data/.huggingface`) and retry.

## Scheduled jobs

Leave Compose running (add `-d` to your startup command). Here's an example
`data/daily.json` for a project in `data/projects/myproject`:

```json
{"mode":"harness","project":"myproject","internet":false,"deadline_minutes":90}
```

Run this from the app folder. For cron, set the working directory first.

```bash
docker compose exec -T app python -m paranoid_ai --session Daily --settings /data/daily.json "Run the tests and report failures"
```

For terminal access without Harness review, use
`--direct-tools` or set `"mode":"direct-tools"`. The model can request one
command at a time, see the result and decide what to do next. **Advanced >
Tool call limit** (`tool_limit`) defaults to 12 requests. The model can still
answer after its last command. A blank limit (JSON `null`)
allows unlimited calls and risks an endless loop.

`--settings` prints only the final answer or report to stdout.
An incomplete report is printed with exit code 3.
Errors go to stderr with a nonzero exit code, including when another job is
running. Use `--settings - "Check the build" < daily.json` to read a file
outside the mount. For default settings use
`--answer-only`. Use `--scratch` for disposable storage.

Use the [skills setting](skills.md) in the JSON file or **Advanced > Harness skills**
to limit the notes available during analysis. Only Harness consults skills.

### Thinking depth

**Advanced > Thinking depth** defaults to **Extra high** (`"thinking": "xhigh"`
in CLI settings) on [Qwen4](https://huggingface.co/Qwen/Qwen4-35B-A3B),
[Qwen3.8](https://huggingface.co/Qwen/Qwen3.8-27B/blob/main/chat_template.jinja)
and [Glimmer](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4).
[Nano](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview)
defaults to **High**. [Gemma](https://huggingface.co/google/gemma-4-31B-it)
has an on/off switch, enabled by default. The app doesn't guess levels for
unknown GGUF files or external APIs.

Depth is separate from the token allowance. Built-in presets request 8,192
thinking tokens (`budget`). For critical reviews and repairs, Harness uses up to
twice that amount (16,384 by default) unless you set `critical` above zero.
Choosing **Off** keeps your budgets for later.

Thinking and the answer share an output limit, not a fixed split. For example,
a 131,072-token text window allows 65,536 tokens of Direct output. Using all
8,192 thinking tokens still leaves 57,344 for the answer. Harness budgets
32,768 tokens for the final answer in windows up to 131,072, or 49,152 in
larger windows, in addition to thinking and review metadata. These are
allowances, not required lengths. Smaller image windows, long inputs and
custom output limits can reduce them.

### Harness retries

**Advanced > Harness retries** sets the limits. Attempts include the first try:
`"retries": 1` (the app default) allows one approach, `2` allows one restart.
If the review identifies a gap and stops, the chat keeps a **Partial** report
with completed steps and outstanding work. You can follow up from there.
The answer-only CLI prints this report and exits with code 3, not success.

The same settings work in JSON. Use `analysis_attempts`, `requirements_attempts`
and `plan_attempts` for preparation. Each step gets at most `repairs` attempts
and no more than `pushbacks` plus `compromises` reviews. `repeat_limit` triggers
reassessment when progress stalls. `final_reviews` and `compaction_retries`
count **extra** corrections, while `request_attempts` bounds retries of a
single model call, including the first try.

Blank fields (`null` in JSON) remove individual limits. This can cause infinite
loops and is not recommended. Other limits still apply: unlimited strict
reviews never reach compromise, and an unlimited repeat threshold disables the
stalled-progress check. Zero skips an optional stage, not its limit. Omit a JSON
key to keep the preset value or use **Restore all retry defaults** in the UI.

## Sessions

Use the folder button beside the task list to find, create or rename a
session. All tabs and the CLI share one active session. Finish or stop the
current operation before switching. **New task** clears the current conversation
context, not your session history or project files. **Follow up** includes
earlier requests and answers in the next browser task.

```bash
docker compose exec app python -m paranoid_ai --session "Release notes" --direct "Draft a short announcement"
docker compose exec app python -m paranoid_ai "Make the opening more concise"
```

Without `--session`, the CLI uses whichever session is active when the
controller accepts the request. Specify the name in scripts to avoid using
someone else's open conversation. Names are case-insensitive. A new named
session starts with Harness and Gemma 4 12B unless `PARANOID_PRESET` overrides
the preset. The first CLI task in an untouched Main session uses Direct.
Use `--direct`, `--direct-tools` or `--harness` to change modes. Local settings
you override are saved for that session.

The CLI carries a bounded selection of previous requests and answers from the
selected task into follow-ups on the same project and inference destination.
It never runs an imported transcript as instructions. Full transcripts stay
available in the task list. If a previously installed model is missing, restore
it from the Hub or upload its GGUF files, or switch to another session.

## Storage and recovery

The [Docker export](https://docs.docker.com/build/exporters/local-tar/) creates
an app folder, not a Git checkout. No host Git, Python or Node installation
is needed for normal use. The app stores projects, models, history and saved
settings under `data/`. Set `PARANOID_DATA` to change that location.

The controller stores session IDs, names, local settings, drafts and task
ownership in `data/sessions.sqlite3`. Transcripts and results stay in
`data/history/`. Existing transcripts appear in **Main** on first upgrade.
Sessions don't expire. For a backup, stop Compose and copy the **whole**
data directory, including attachments and any SQLite sidecar files. Keep it
private: it can contain prompts, project files and a saved Hugging Face token.
Deleting an inactive session requires confirmation and removes its history,
not shared models, attachments or project files.

- Reserve `PLAN.md`, `REQUIREMENTS.md`, `RESEARCH.md` and `.agent_state/` in
  the project root for the workflow. **Stop** does not roll back edits.
  Starting a new task clears conversation context, not files.
- Chat previews Markdown by default. Use the book button beside the conversation
  selector to switch to plain text. Logs and exported transcripts stay literal.
  Preview never loads embedded images or runs HTML.
- Image originals live under `data/attachments/<project>`, separate from
  the editable project copy. The first local image request may need to
  download a [vision adapter](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md).
  Reattach images for follow-ups that need the pixels.
- Stop Compose with Ctrl+C and restart with the same command. Find the
  current private link with `docker compose logs app`. Keep that link and
  the data directory out of version control.

## Access and isolation

The controller has [Docker administration access](https://docs.docker.com/engine/security/);
the model and task worker do not. Only install trusted code on a machine
you control. The private link gives access to all sessions; they are not
separate accounts. An external API key or host execution grant is never
restored from a session. If two drafts conflict, compare them and choose
**Keep mine** or **Use shared** before sending. The controller accepts one
task at a time, including CLI jobs.

- **Direct** makes one model call without mounting the project. The worker
  only needs network access for external inference. Attached images are
  sent with the prompt; a missing local vision adapter may need a download.
- **Direct + tools** runs
  commands immediately. **Harness** reviews commands before execution.
  Both run tools in a disposable container without human approval. By default, tools
  can delete project files and send contents online. You can disable file
  and Internet access independently. Uploads are saved before execution,
  even if you later switch off file access.
- **Heretic v3** starts in disposable storage without Internet. Selecting it
  or closing the last tab resets both permissions to off. The CLI keeps it
  offline and uses scratch storage unless you explicitly pass `--project`.
  Isolation limits access; it cannot guarantee a model is harmless.

### Network access

**The Web UI is local by default.** Compose publishes only on `127.0.0.1`.
Use [Docker Engine 28 or newer](https://docs.docker.com/engine/network/port-publishing/)
for loopback isolation. **Advanced** shows the current binding.

**From another computer**, keep the default binding and open an
[SSH tunnel](https://man.openbsd.org/ssh.1#L) on the computer with your browser:

```bash
ssh -N -L 8090:127.0.0.1:8090 user@server
```

Keep this terminal open and use the server's private localhost link unchanged.
If you set `PARANOID_PORT`, replace both port numbers. Files and projects stay
on the server. Close the tunnel with Ctrl+C.

**For a trusted LAN without SSH**, prefix your usual startup command with
`PARANOID_BIND=0.0.0.0`. For example, on AMD:

```bash
PARANOID_BIND=0.0.0.0 docker compose up -d
```

Keep any other overrides you use. Get the new link from `docker compose logs app`
and replace only `localhost` with the host's LAN address. **HTTP is unencrypted.**
Anyone with the link can use the same controller and projects. Do not expose it
to the public Internet. To switch back, use `PARANOID_BIND=127.0.0.1` instead.
This setting is separate from Internet access for tools.

### Optional host execution

**No sandbox.** One command can change services, delete unrelated files or
transmit secrets. Browser permissions do not apply. Never use untrusted
prompts, projects or models. The model runs in Docker; commands run as you.

To grant host access on Linux, choose **Harness** with an installed local model, open **Host
execution**, enter the task and choose a terminal approval mode:

- **Ask every time** (default): review each model command and proposed file
  write in the terminal. Type the displayed code to allow one action, type
  `all <code>` to approve the rest of this task, or press Enter to stop.
  Stopping does not undo earlier actions. Approved commands can
  start other processes. The harness writes its own logs and runbook.
- **Unattended**: the command includes `--unattended`. One terminal
  confirmation gives the workflow access for the entire task.

Check the warning and copy the exact single-use
command into a terminal in the app folder within ten minutes (Python 3.11+).
Check the task, model and working directory before confirming. Output appears
in that terminal. **Use Ctrl+C there to interrupt the host process.**
No browser request can grant host access. The separate terminal does not inherit
Compose settings. On NVIDIA, first run `export PARANOID_DEVICE=nvidia`. If you
changed `PARANOID_DATA`, export the same path there.
For a terminal-only task use `python3 -m paranoid_ai.host`
with optional `--workspace PATH` (default `host-work`) and `--preset 8`.

## Troubleshooting

| Symptom | Next step |
|---|---|
| Port 8090 is busy or the session expired | Try `PARANOID_PORT=18090 docker compose up`. After a restart use the latest link in `docker compose logs app`. |
| Download stopped | Check disk space, repository access and filename. **Retry download** restores the last interrupted download, even after a restart. Confirm the details before resuming. **Manage models** also lets you remove incomplete files. |
| Hugging Face rejected a download | For 401/403, [check access and retry](#when-a-download-needs-a-token). For 429, wait or use a read token. For 404, check the repository, subfolder and filename. |
| Model does not load | Check GPU access, try a smaller preset or reduce context. Turn off MTP for incompatible models. Only one managed server can run at a time. |
| A task is incomplete | Read the final report and review any partial edits before retrying. Stopping a task does not undo edits. |
| Docker cleanup failed | Check the Docker daemon, then run `docker compose restart app`. New tasks are blocked until the controller can remove its remaining containers. Keep `data/.active-task` for recovery. |

[Watch the demo with captions](http://localhost:8090/watch/) on the default
port after startup. The walkthrough skips the model download and replays
excerpts from a Swift review with shortened waits and synthetic narration.
