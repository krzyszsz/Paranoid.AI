# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@e1860e381f8e/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@e1860e381f8e/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/agenticFeedbackCoding/e1860e381f8e1113a72e0766e6cc7f850e3ab062/docs/demo.mp4) · [Local player with captions](http://localhost:8090/watch/) after startup

A local coding assistant that checks its own work. **Direct** gives you a fast,
zero-shot answer. **Harness** lets the model edit a project, test the result,
challenge its assumptions and repair mistakes. The clip replays a real review
in which the file was right and the model's test was wrong. Startup and
inference are shortened; the narration is synthetic.

```text
Browser or CLI → Local controller → Direct  → Answer
                                  ↳ Harness → Analyse → Plan → Work → Review
                                                        ↑             ↓
                                                        └── Repair ───┘
```

## Start

On Linux with AMD graphics, install Docker Engine with BuildKit and Compose.
Start in a directory that doesn't already contain a `Paranoid.AI` folder.
**The default Swift Qwen4 model needs about 35 GB of disk and targets 40–50 GB
of available memory.** For a smaller machine, put `PARANOID_INSTALL=8` just before
`docker compose` in the command below. [Other GPUs and CPU](#other-hardware).

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/agenticFeedbackCoding.git#d0d4771852077235e2312211b0922bdb8930b925 && cd Paranoid.AI && docker compose up --build
```

Already in the source checkout? Just run **`docker compose up --build`**.
The first build compiles llama.cpp. Open the private localhost link printed
by the app to follow the download. **No token is needed for the public presets.**
Once the model is installed, type a prompt and choose
**Direct** for an answer or **Harness** for work that needs tools and review.
The model loads on demand. Stop with Ctrl+C; restart with `docker compose up`.
Recover the private link with `docker compose logs app`.

The [Docker export](https://docs.docker.com/build/exporters/local-tar/) creates
a local app folder, not a Git checkout. No host Git, Python or Node installation
is needed for normal use. The **controller** has [Docker administration
access](https://docs.docker.com/engine/security/); the model and task worker do
not. Only install trusted code on a machine you control.

## Choose a model

Set `PARANOID_INSTALL` to a preset below to install it on startup, or to
`none` to choose later. For example, from the app folder:

```bash
PARANOID_INSTALL=12 docker compose up --build
```

An empty library starts downloading Swift automatically. Otherwise the app
reuses installed models. To switch, choose a **Memory preset**, then **Manage
models**. Use the suggested download, enter a repository and GGUF filename,
or drop all parts of a local GGUF. Downloads resume and are checked against
Hugging Face SHA-256 hashes. Local uploads get a header check only.

**GB RAM** is the memory to set aside for inference. **B** in a model name
means billions of parameters, not gigabytes. Disk usage is approximate.

| Preset ID | Available RAM | Model | Disk | Context tokens | Thinking budget | MTP |
|---|---:|---|---:|---:|---:|---|
| `48` (default) | 48 GB | Swift Qwen4 35B A3B QUASAR-Q4_K_XL | 35.1 GB | 65,536 | 4,096 | Yes |
| `Original` | 48 GB | Qwen4 35B A3B UD-Q4_K_XL | 36.2 GB | 65,536 | 4,096 | Yes |
| `24` | 24 GB | Qwen2.5 Coder 14B Instruct Q4_K_M | 9.0 GB | 32,768 | Model default | No |
| `12` | 12 GB | Qwen2.5 Coder 7B Instruct Q4_K_M | 4.7 GB | 32,768 | Model default | No |
| `8` | 8 GB | Qwen2.5 Coder 3B Instruct Q4_K_M | 2.1 GB | 16,384 | Model default | No |

These are memory targets, not guaranteed fits. Allow additional memory for
the OS and tools. The Swift Strix Halo
preset uses three draft tokens, a 2,048-token microbatch, a 4 GiB prompt
cache and requests Flash Attention. The current Vulkan build falls back for
Swift's sparse K/V rows. **Advanced** includes sampling, context, offload,
thinking and review limits. Use the info buttons for explanations. Save a
named preset to reuse your choices in the browser or CLI.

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

## Work on a project

Put a copy in `data/projects/myproject`, enter `myproject` under **Workspace**,
choose **Harness** and describe the change. The folder button copies its path.
Reserve `PLAN.md`, `REQUIREMENTS.md`, `RESEARCH.md` and `.agent_state/` at the
project root for the workflow. Back up existing files with those names first.
Paste or drop images to insert project file references, not vision input.

### What gets saved

- The data directory holds projects, models, named presets and history. After
  a run finishes, export its transcript as JSON. Import a version 1 archive
  (up to 32 MiB) to read it elsewhere. Imports never run commands. Each
  submission starts a new task.
- Reloading a tab restores the project, selected preset or local model,
  file and Internet permissions, and the active or last selected conversation.
  Save a preset before reloading to keep parameter edits. Drafts, external
  engine selection and host consent are not restored.
- The theme is shared across tabs in the same browser. The private session
  link changes when the controller restarts.

### Command line

From a second terminal in the app folder, use the same controller:

```bash
docker compose exec app python -m paranoid_ai "Explain a stable sort"
docker compose exec app python -m paranoid_ai --harness --project myproject --offline "Verify the build"
```

To download a preset without opening the browser:

```bash
docker compose exec app python -m paranoid_ai --download --preset 48
```

On an access denial the CLI exits with the host path and expected token format.
Put the read token in `data/.huggingface` (`$PARANOID_DATA/.huggingface` with
custom storage), one line starting with `hf_` without quotes or `HF_TOKEN=`.
Restrict the file to your account (`chmod 600 data/.huggingface`) and retry.

Use `--preset NAME` for a built-in or saved preset and `--scratch` for disposable
storage. Set `PARANOID_DATA` to relocate the data directory. Keep it and the
private URL out of version control. If you use the host terminal, export the
same data path there too.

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

- **Direct** sends just the prompt. **Harness** runs tools in a disposable
  container. Project files and Internet default to on. Tools can delete files
  and send contents online. Disable either permission independently. Uploads
  are saved before execution, even if you later switch off file access.
- **Host execution is unsandboxed.** One task can change services, delete
  unrelated files or transmit secrets without further permission. Browser
  permissions do not apply. Never use untrusted prompts, projects or models.
  The model still runs in Docker; the workflow and commands run as you.

To grant host access on Linux, select an installed local model, open **Host
execution**, enter the task and check the warning. Copy the single-use
command into a terminal in the app folder within ten minutes (Python 3.11+).
Check the task, model and working directory before confirming. Output appears
in that terminal. No browser request or imported transcript can start host
execution by itself. For a terminal-only task use `python3 -m paranoid_ai.host`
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
ending in `/v1`, then enable **External engine**. It must accept the alias
`local-gguf`. External mode requires networking and ignores local loading
settings. Stop other model servers before starting a managed run.

## Troubleshooting

| Symptom | Next step |
|---|---|
| Port 8090 is busy or the session expired | Try `PARANOID_PORT=18090 docker compose up`. After a restart use the latest link in `docker compose logs app`. |
| Download stopped | Check disk space, repository access and filename. In **Manage models**, resume the download or remove incomplete files. |
| Hugging Face rejected a download | For 401/403, [check access and retry](#when-a-download-needs-a-token). For 429, wait or use a read token. For 404, check the repository, subfolder and filename. |
| Model does not load | Check GPU access, try a smaller preset or reduce context. Turn off MTP for incompatible models. Only one managed server can run at a time. |
| A task is incomplete | Read the final report and review any partial edits before retrying. Stopping a task does not undo edits. |

## Why Paranoid.AI?

The name means **paranoid about quality**. In Harness mode the model checks
each step against the request and the evidence, challenges its own conclusions,
and can repair mistakes before a final review. Those checks take time and can
still miss things. Direct mode skips them when you just want a quick answer.

## Benchmarks

**Results pending.** The [frozen comparison](docs/measurement.md#frozen-comparison)
covers 40 tasks in zero-shot and Harness modes for seven models. Pass counts
and timings will be published here after all 560 submissions and independent
grading are complete. No partial scores are presented as final results.

[Architecture](docs/design.md) · [How we test and measure](docs/measurement.md)
