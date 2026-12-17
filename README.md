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
**The default model is Swift Qwen4 (35 GB) and targets 40–50 GB of available
memory.** For a smaller machine, put `PARANOID_INSTALL=8` just before
`docker compose` in the command below. [Other GPUs and CPU](#other-hardware).

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/agenticFeedbackCoding.git#28f6e13fdf420fd6b13ad8fc021ec63a33fe1fa8 && cd Paranoid.AI && docker compose up --build
```

Already in the source checkout? Just run **`docker compose up --build`**.
The first build compiles llama.cpp. Open the private localhost link printed
by the app. On first download, paste your own [Hugging Face read token](https://huggingface.co/settings/tokens)
and choose **Download**, or drop local GGUF files without a token.
Once installed, type a prompt and choose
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

Without an override the app reuses installed models. An empty library selects
Swift and starts the download automatically if your token is already saved.
For a new model, select a **Preset**, then **Manage
models**. Use the suggested download, enter a Hugging Face repository and GGUF
filename, or drop all parts of a local GGUF. Downloads resume and are checked
against Hugging Face SHA-256 hashes. Local uploads get a header check only.

Paranoid.AI requires a token for every Hugging Face download, even for public
models. The browser saves it once as a private plaintext file, `data/.huggingface`.
Replace it in **Manage models** or delete the file to forget it. Installed
models work without a token. For gated models, request access on Hugging Face first.

| Preset | Suggested model | Context | Thinking | Native MTP |
|---|---|---:|---:|---|
| 48 (default) | Swift Qwen4 35B A3B QUASAR-Q4_K_XL | 65,536 | 4,096 | Yes |
| Original | Qwen4 35B A3B UD-Q4_K_XL | 65,536 | 4,096 | Yes |
| 24 | Qwen2.5 Coder 14B Instruct Q4_K_M | 32,768 | Off | No |
| 12 | Qwen2.5 Coder 7B Instruct Q4_K_M | 32,768 | Off | No |
| 8 | Qwen2.5 Coder 3B Instruct Q4_K_M | 16,384 | Off | No |

These are memory targets, not guaranteed fits. Allow additional memory for
the OS and tools. Swift needs about 35 GB of disk for weights. Its Strix Halo
preset uses three draft tokens, a 2,048-token microbatch, a 4 GiB prompt
cache and requests Flash Attention. The current Vulkan build falls back for
Swift's sparse K/V rows. **Advanced** includes sampling, context, offload,
thinking and review limits. Use the info buttons for explanations. Save a
named preset to reuse your choices in the browser or CLI.

## Work on a project

Put a copy in `data/projects/myproject`, enter `myproject` under **Workspace**,
choose **Harness** and describe the change. The folder button copies its path.
Reserve `PLAN.md`, `REQUIREMENTS.md`, `RESEARCH.md` and `.agent_state/` at the
project root for the workflow. Back up existing files with those names first.
Paste or drop images to insert project file references, not vision input.
Saved runs are available in History. Export or import a JSON transcript to read
it elsewhere. Each submission starts a new task, not a continuation of an import.

From a second terminal in the app folder, use the same controller:

```bash
docker compose exec app python -m paranoid_ai "Explain a stable sort"
docker compose exec app python -m paranoid_ai --harness --project myproject --offline "Verify the build"
```

For a **CLI-only download**, put your read token in `data/.huggingface`
(`$PARANOID_DATA/.huggingface` with custom storage). Use one line containing
only the token starting with `hf_`, without quotes or `HF_TOKEN=`. Restrict
the file to your account (`chmod 600 data/.huggingface`). Then run:

```bash
docker compose exec app python -m paranoid_ai --download --preset 48
```

If the token is missing, the CLI exits with the exact host path and format.
It never asks you to put a secret on the command line.

Use `--preset NAME` for a built-in or saved preset and `--scratch` for disposable
storage. Set `PARANOID_DATA` to relocate the data directory. Keep it and the
private URL out of version control. If you use the host terminal, export the
same data path there too.

## Access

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
| Model does not load | Check GPU access, try a smaller preset or reduce context. Turn off MTP for incompatible models. Only one managed server can run at a time. |
| A task is incomplete | Read the final report and review any partial edits before retrying. Stopping a task does not undo edits. |

## Benchmarks

**Results pending.** The [frozen comparison](docs/measurement.md#frozen-comparison)
covers 40 tasks in zero-shot and Harness modes for seven models. Pass counts
and timings will be published here after all 560 submissions and independent
grading are complete. No partial scores are presented as final results.

[Architecture](docs/design.md) · [How we test and measure](docs/measurement.md)
