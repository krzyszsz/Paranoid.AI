# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@e1860e381f8e/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@e1860e381f8e/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/agenticFeedbackCoding/e1860e381f8e1113a72e0766e6cc7f850e3ab062/docs/demo.mp4) · [Local player with captions](http://localhost:8090/watch/) after startup

**Run a local model that checks its own work.** Choose **Direct** for a quick
answer or **Harness** to edit a project, run tests and challenge the result.
In the walkthrough, the model finds the mistake in its own test.

```text
Browser or CLI → Local controller → Direct  → Answer
                                  ↳ Harness → Analyse → Plan → Work → Review
                                                        ↑             ↓
                                                        └── Repair ───┘
```

## Quick start

On Linux with AMD graphics, install Docker Engine with BuildKit and Compose.
Start in a directory that doesn't already contain a `Paranoid.AI` folder.
**The default Swift Qwen4 model needs about 35 GB of disk and targets 40–50 GiB
of available memory.** For a smaller machine, put `PARANOID_INSTALL=12` just
before `docker compose` in the command below. [Other GPUs and CPU](#other-hardware).

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/agenticFeedbackCoding.git#d51faf4355c50a1c1279d7754a5805dab703b208 && cd Paranoid.AI && docker compose up --build
```

Already in the source checkout? Just run **`docker compose up --build`**.
The first build compiles llama.cpp. Open the private localhost link printed
by the app to follow the download. **A Hugging Face token is optional.**
Some models [require access](#when-a-download-needs-a-token).
The model loads when you send your first prompt. Stop Compose with Ctrl+C;
restart with `docker compose up`.
Recover the private link with `docker compose logs app`.

The [Docker export](https://docs.docker.com/build/exporters/local-tar/) creates
a local app folder, not a Git checkout. No host Git, Python or Node installation
is needed for normal use. The **controller** has [Docker administration
access](https://docs.docker.com/engine/security/); the model and task worker do
not. Only install trusted code on a machine you control.

## Work on a project

Put a copy of your project in `data/projects/myproject`. Enter `myproject`
under **Workspace** and describe the change. The Web UI starts in **Harness**
mode. Switch to **Direct** for a single answer without tools. The folder
button copies the path. Reserve `PLAN.md`, `REQUIREMENTS.md`, `RESEARCH.md`
and `.agent_state/` in the project root for the workflow.

- **Stop** interrupts a Docker task. Edits already made stay on disk.
  **Follow up** starts a new run with the original request and recent user
  turns and final answers from the same project. Earlier text may be clipped.
  **New task** starts with no earlier conversation. It does not delete files:
  with project access on, the model can still inspect the project.
- **Advanced** lets you set a task deadline or response timeout in minutes.
  Both are blank by default. A deadline includes loading and reviews. The
  response timeout applies to individual inference calls. Startup checks,
  tool limits and review counts are separate.
- **Run statistics** above the chat shows elapsed time, token speed, context
  and system load. Open it for cache hits, call counts and draft acceptance.
  RAM and GPU readings cover the machine, not just this task. Unsupported
  counters show `n/a`.

### Images

Paste, drop or attach up to four images (20 MiB combined) with **Project
files** enabled. The prompt shows a path in `/project`; remove the reference
to omit the image. Original uploads are kept in `data/attachments/<project>`
beside history, separate from the editable project copy. Attach images again
for follow-ups that need the pixels.

With a compatible local preset, the first image request needs Internet to
download the matching [vision adapter](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md).
Later requests can use it offline. Coder 3B is text-only. External endpoints
must support image input and receive the selected images.

## Choose a model

Set `PARANOID_INSTALL` to a preset below to install it on startup, or to
`none` to choose later. For example, from the app folder:

```bash
PARANOID_INSTALL=12 docker compose up --build
```

By default a fresh library downloads Swift. To switch, choose a **Memory
preset** and open **Manage models** if the weights aren't installed. Use the
suggested download, enter a repository and GGUF filename, or drop all parts
of a local GGUF. Downloads are checked against Hugging Face SHA-256 hashes.
Local uploads get a header check only.

**GiB RAM** is the memory to set aside for inference. **B** in a model name
means billions of parameters, not gigabytes. Disk usage is approximate.

| Preset ID | Available RAM | Model | Disk | Context tokens | Thinking budget | MTP |
|---|---:|---|---:|---:|---:|---|
| `48` (default) | 48 GiB | Swift Qwen4 35B A3B QUASAR-Q4_K_XL | 35.1 GB | 65,536 | 4,096 | Yes |
| `Original` | 48 GiB | Qwen4 35B A3B UD-Q4_K_XL | 36.2 GB | 65,536 | 4,096 | Yes |
| `Heretic` | 48 GiB | Qwen4 35B A3B Heretic v3 UD-Q4_K_XL (uncensored) | 36.2 GB | 65,536 | 4,096 | Yes |
| `Gemma` | 40 GiB | Gemma 4 31B QAT UD-Q4_K_XL + draft head | 17.6 GB | 65,536 | 4,096 | Yes |
| `24` | 24 GiB | Swift Qwen4 35B A3B QUASAR-Q3_K_XL (SSD) | 30.9 GB | 32,768 | 2,048 | Yes |
| `12` | 12 GiB | Qwen3.5 9B UD-Q4_K_XL | 6.0 GB | 32,768 | 2,048 | No |
| `8` | 8 GiB | Qwen2.5 Coder 3B Instruct Q4_K_M | 2.1 GB | 16,384 | Model default | No |

These are memory targets, not guaranteed fits. Allow additional memory for
the OS and tools. The default Swift Strix Halo
preset uses three draft tokens, a 2,048-token microbatch, a 4 GiB prompt
cache and requests Flash Attention. The current Vulkan build falls back for
Swift's sparse K/V rows. **Advanced** includes sampling, context, offload,
thinking and review limits. Use the info buttons for explanations. Save a
named preset to reuse your choices in the browser or CLI.

**Experimental SSD preset:** `24` uses a lighter Swift quantization
and reads supported rows of the large embedding table from disk on demand.
Use a local SSD. It still puts all eligible layers on the GPU. **Advanced →
GPU layers** can move layers to the CPU, trading speed for less GPU allocation,
not necessarily less total RAM. [Short Vulkan checks passed; sustained use is unverified](docs/measurement.md#swift-on-an-ssd).
For Gemma, Manage models downloads the separate MTP head automatically. For
manual import include `mtp-gemma-4-31B-it-Q4_0.gguf` alongside the main GGUF.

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

## History and shared tabs

Open the private link in another tab to share the draft, project, settings,
permissions and selected conversation. Everyone using that link can see
these changes and stop a run. The controller accepts one task at a time,
including CLI submissions. Tabs reconnect automatically after a short outage.

Save a named preset to keep your tuning after closing the workspace.
Projects, models, presets and run history live under `data/`. Export a
finished transcript as JSON to read it elsewhere. Imported v1 archives
(up to 32 MiB) are read-only and exclude images and statistics.
Set `PARANOID_DATA` to relocate storage. Keep it and the private URL out
of version control.

## Command line and cron

From a second terminal in the app folder, use the same controller. The CLI
defaults to **Direct** so scripts must opt in to tool use:

```bash
docker compose exec app python -m paranoid_ai "Explain a stable sort"
docker compose exec app python -m paranoid_ai --harness --project myproject --offline "Verify the build"
```

For a scheduled job, leave Compose running (`docker compose up -d`) and use
`-T` from the app folder. For example, create `data/daily.json`:

```json
{"preset":"48","mode":"harness","project":"myproject","internet":false,"deadline_minutes":90}
```

```bash
docker compose exec -T app python -m paranoid_ai --settings /data/daily.json "Run the project tests and report failures"
```

`--settings` prints only the Direct answer or Harness final report to stdout.
Errors go to stderr with a nonzero exit code, including when another job is
running. Use `--settings - "Check the build" < daily.json` to read a file
outside the mount. For default settings use
`--answer-only`. Use `--scratch` for disposable storage.

To download a preset without opening the browser:

```bash
docker compose exec app python -m paranoid_ai --download --preset 48
```

On an access denial the CLI exits with the host path and expected token format.
Put the read token in `data/.huggingface` (`$PARANOID_DATA/.huggingface` with
custom storage), one line starting with `hf_` without quotes or `HF_TOKEN=`.
Restrict the file to your account (`chmod 600 data/.huggingface`) and retry.

## Access

**The Web UI is local by default.** Compose publishes only on `127.0.0.1`.
Use [Docker Engine 28 or newer](https://docs.docker.com/engine/network/port-publishing/)
for loopback isolation. **Advanced** shows the current binding. To share on
all IPv4 interfaces on a trusted network, run:

```bash
PARANOID_BIND=0.0.0.0 docker compose up -d
```

Keep any other overrides you use. Get the new link from `docker compose logs app`
and replace only `localhost` with the host's LAN address. **HTTP is unencrypted.**
Anyone with the link can use the same controller and projects. Do not expose it
to the public Internet. To switch back, run
`PARANOID_BIND=127.0.0.1 docker compose up -d`. This setting is separate from
Internet access for tools.

- **Direct** makes one model call with no tools. **Harness** runs tools in a
  disposable container. Neither requires human approval. Project files and
  Internet default to on. Tools can delete files
  and send contents online. Disable either permission independently. Uploads
  are saved before execution, even if you later switch off file access.
- **Heretic v3** starts in disposable storage without Internet. Selecting it
  or reloading the page resets both permissions to off. The CLI keeps it
  offline and uses scratch storage unless you explicitly pass `--project`.
  Isolation limits access; it cannot guarantee a model is harmless.

### Optional host execution

**No sandbox.** One command can change services, delete unrelated files or
transmit secrets. Browser permissions do not apply. Never use untrusted
prompts, projects or models. The model runs in Docker; commands run as you.

To grant host access on Linux, select an installed local model, open **Host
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
If you changed `PARANOID_DATA`, export the same path there. No browser
request can grant host access. For a terminal-only task use `python3 -m paranoid_ai.host`
with optional `--workspace PATH` (default `host-work`) and `--preset 8`.

## Other hardware

- **Linux AMD:** tested on Radeon 8060S. Vulkan uses `/dev/dri/renderD128`;
  override `PARANOID_RENDER_NODE` for another render node.
- **Linux NVIDIA:** install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
  Try `PARANOID_DEVICE=nvidia PARANOID_INSTALL=12 docker compose up --build`.
  This selects the [llama.cpp CUDA server](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md).
- **Windows NVIDIA:** enable [Docker Desktop GPU support with WSL2](https://docs.docker.com/desktop/features/gpu/).
  Try the NVIDIA command from a WSL2 Linux checkout. Neither NVIDIA path has been verified here.
- **Windows AMD:** Docker Desktop does not provide the same NVIDIA GPU path.
  Use native Linux, CPU or a separate inference endpoint.
- **CPU:** try `PARANOID_DEVICE=cpu PARANOID_INSTALL=8 docker compose up --build`.

Set `PARANOID_ENGINE` to override the managed llama-server image. For a different
engine, set `PARANOID_ENDPOINT` to a worker-reachable OpenAI-compatible base URL
ending in `/v1`, then choose **Advanced → Inference engine → External endpoint**. It must accept the alias
`local-gguf`. External mode requires networking and ignores local loading
settings. Stop other model servers before starting a managed run.

## Troubleshooting

| Symptom | Next step |
|---|---|
| Port 8090 is busy or the session expired | Try `PARANOID_PORT=18090 docker compose up`. After a restart use the latest link in `docker compose logs app`. |
| Download stopped | Check disk space, repository access and filename. **Retry download** restores the last interrupted download, even after a restart. Confirm the details before resuming. **Manage models** also lets you remove incomplete files. |
| Hugging Face rejected a download | For 401/403, [check access and retry](#when-a-download-needs-a-token). For 429, wait or use a read token. For 404, check the repository, subfolder and filename. |
| Model does not load | Check GPU access, try a smaller preset or reduce context. Turn off MTP for incompatible models. Only one managed server can run at a time. |
| A task is incomplete | Read the final report and review any partial edits before retrying. Stopping a task does not undo edits. |
| Docker cleanup failed | Check the Docker daemon, then run `docker compose restart app`. New tasks are blocked until the controller can remove its remaining containers. Keep `data/.active-task` for recovery. |

## Why Paranoid.AI?

The name means **paranoid about quality**. In Harness mode the model checks
each step against the request and the evidence, challenges its own conclusions,
and can repair mistakes before a final review. Those checks take time and can
still miss things. Direct mode skips them when you just want a quick answer.
The video replays a real review with shortened startup and inference times
and synthetic narration.

## Benchmarks

**Results pending.** The [frozen comparison](docs/measurement.md#frozen-comparison)
covers 40 tasks in zero-shot and Harness modes for seven models. Pass counts
and timings will be published here after all 560 submissions and independent
grading are complete. No partial scores are presented as final results.

[Architecture](docs/design.md) · [How we test and measure](docs/measurement.md)
