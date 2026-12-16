# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@e1860e381f8e/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@e1860e381f8e/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/agenticFeedbackCoding/paranoai/compose-preview/docs/demo.mp4) · [Local player with captions](http://localhost:8090/watch/) after startup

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

On Linux with AMD graphics, Docker Engine, Compose v2 and Git:

```bash
git clone -b paranoai/compose-preview https://github.com/krzyszsz/agenticFeedbackCoding.git Paranoid.AI && cd Paranoid.AI && docker compose up --build
```

Open the private localhost link printed by the app. Choose **Manage models**,
download the suggested model or drop all its GGUF shards, then enter your
prompt. The first build compiles llama.cpp. Stop with Ctrl+C; restart with
`docker compose up`. Retrieve the link with `docker compose logs app`.

To install a model automatically, use `PARANO_INSTALL=48 docker compose up --build`
in the checkout. Choose a smaller preset if needed. You can change models or
remove weights later in **Manage models**. Downloads resume and are checked
against Hugging Face SHA-256 hashes. An optional access token is saved in
`data/.huggingface` as restricted plaintext.

| Preset | Suggested model | Context | Thinking | Native MTP |
|---|---|---:|---:|---|
| 48 (default) | Swift Qwen4 35B A3B QUASAR-Q4_K_XL | 65,536 | 4,096 | Yes |
| 24 | Qwen2.5 Coder 14B Instruct Q4_K_M | 32,768 | Off | No |
| 12 | Qwen2.5 Coder 7B Instruct Q4_K_M | 32,768 | Off | No |
| 8 | Qwen2.5 Coder 3B Instruct Q4_K_M | 16,384 | Off | No |

These are memory targets, not guaranteed fits. Allow additional memory for
the OS and tools. Swift needs about 35 GB of disk for weights. Its Strix Halo
preset uses three draft tokens, a 2,048-token microbatch, a 4 GiB prompt
cache and requests Flash Attention. The current Vulkan build falls back for
Swift's sparse K/V rows. **Advanced** includes sampling, context, offload,
thinking and review limits. Save a named preset to reuse your choices.

## Work on a project

Put a copy in `data/projects/myproject`, enter `myproject` under **Workspace**,
choose **Harness** and describe the change. The folder button copies its path.
Reserve `PLAN.md`, `REQUIREMENTS.md`, `RESEARCH.md` and `.agent_state/` at the
project root for the workflow. Back up existing files with those names first.
Paste or drop images to insert project file references, not vision input.
Saved runs are available in History. Export or import a JSON transcript to read
it elsewhere. Each submission starts a new task, not a continuation of an import.

From a second terminal in the checkout, use the same controller:

```bash
docker compose exec app python -m paranoai "Explain a stable sort"
docker compose exec app python -m paranoai --harness --project myproject --offline "Verify the build"
```

Use `--preset NAME` for a built-in or saved preset and `--scratch` for disposable
storage. Set `PARANO_DATA` to relocate the data directory. Keep it and the
private URL out of version control.

## Access

- **Direct** sends just the prompt. **Harness** runs tools in a disposable
  container. Project files and Internet default to on. Tools can delete files
  and send contents online. Disable either permission independently. Uploads
  are saved before execution, even if you later switch off file access.
- The local controller uses the Docker socket, which grants host administration
  privileges. Only run a trusted build on your own computer. Never share the
  private URL. The worker gets neither the socket nor the model library.
- **Host execution is unsandboxed.** In a trusted checkout on Linux, run
  `python3 -m paranoai.host` (Python 3.11+) and enter a task. Optional:
  `--workspace PATH` (default `host-work`) and `--preset 8` for smaller installed
  weights. Read the warning before confirming. For that one task commands
  run as your account without further confirmation. They can change services,
  delete unrelated files or transmit secrets. Browser permissions do not apply.
  Do not use untrusted models, prompts or projects. The model remains in Docker.
  No web request or transcript can enable host mode.

## Other hardware

- **Linux AMD:** tested on Radeon 8060S. Vulkan uses `/dev/dri/renderD128`;
  override `PARANO_RENDER_NODE` for another render node.
- **Linux NVIDIA:** install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
  Try `PARANO_DEVICE=nvidia PARANO_INSTALL=12 docker compose up --build`.
  This selects the [llama.cpp CUDA server](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md).
- **Windows NVIDIA:** enable [Docker Desktop GPU support with WSL2](https://docs.docker.com/desktop/features/gpu/).
  Try the NVIDIA command from a WSL2 Linux checkout. Neither NVIDIA path has been verified here.
- **Windows AMD:** Docker Desktop does not provide the same NVIDIA GPU path.
  Use native Linux, CPU or a separate inference endpoint.
- **CPU:** try `PARANO_DEVICE=cpu PARANO_INSTALL=8 docker compose up --build`.

Set `PARANO_ENGINE` to override the managed llama-server image. For a different
engine, set `PARANO_ENDPOINT` to a worker-reachable OpenAI-compatible base URL
ending in `/v1`, then enable **External engine**. It must accept the alias
`local-gguf`. External mode requires networking and ignores local loading
settings. Stop other model servers before starting a managed run.

[Architecture](docs/design.md) · [How we test and measure](docs/measurement.md)
