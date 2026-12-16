# Paranoid.AI

[![Paranoid.AI: a model corrects its own test](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@5d4cd2f/docs/demo.mp4)

**[Watch with sound (30s)](https://cdn.jsdelivr.net/gh/krzyszsz/agenticFeedbackCoding@5d4cd2f/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/agenticFeedbackCoding/paranoai/compose-preview/docs/demo.mp4) · [Local player with captions](http://localhost:8090/watch/) after startup

The silent preview replays selected review summaries from a real Swift QUASAR
run. The narrated version includes synthetic speech and original music.
If your browser downloads the MP4, open the downloaded file or use the play
button in the app.

Ask a local model for a quick answer, or let it work in a project, test its
changes, challenge its assumptions and repair mistakes. **Direct** is one
response. **Harness** trades time for verification.

```text
Browser or CLI → Local controller → Direct  → Answer
                                  ↳ Harness → Analyse → Plan → Work → Review
                                                        ↑             ↓
                                                        └── Repair ───┘
```

## Start

With Docker Engine, Compose v2+, Git and a working AMD Linux GPU driver:

```bash
git clone -b paranoai/compose-preview https://github.com/krzyszsz/agenticFeedbackCoding.git Paranoid.AI && cd Paranoid.AI && docker compose up --build
```

Open the private localhost link printed by the app. Choose **Manage models**
and download the suggested GGUF or drop all its shards. The first build compiles
llama.cpp. To download Swift QUASAR automatically instead, prefix the Compose
command with `PARANO_INSTALL=48`. Stop with Ctrl+C. Restart with `docker compose up`.

The default targets Strix Halo: Swift Qwen4 QUASAR-Q4_K_XL, 65,536 context,
built-in MTP (3 draft tokens), microbatch 2,048 and 4 GiB prompt cache.
Allow at least 35.11 GB disk for weights in addition to the Docker build.
The 8, 12 and 24 GB presets suggest smaller Qwen2.5 Coder models. These
are estimates, not certified memory limits. Select a preset before downloading
or set `PARANO_PRESET` and `PARANO_INSTALL` to the same size at startup.

## Work on a project

Put your files under `data/projects/myproject`, select or type `myproject`,
choose Harness and describe your task. Start on a copy. Drop or paste images
to insert file references, not vision input. Each submission starts a new task.
History is saved locally. Imported JSON transcripts are for reading, not
executable state. Advanced settings can be saved as named presets.

From a second terminal in the checkout, use the same API through Compose:

```bash
docker compose exec app python -m paranoai "Explain a stable sort"
docker compose exec app python -m paranoai --harness --project myproject --offline "Verify the build"
```

## Permissions

**Host review** shows a local terminal command for inspecting a saved run's
tool proposals. This is read-only. It opens no command listener and grants
the model no host privileges. Treat even apparently harmless proposals as
untrusted, especially from models without refusal training.

- Project and internet access default to **on**. Harness tools can modify or
  delete project files and send contents over the network. Direct sends only
  the prompt. Turn off Project files for disposable storage, or Internet for
  an internal-only worker network. Attachments are saved before the run.
- The trusted controller has Docker socket access, effectively administrator
  access. Do not expose it to others. The disposable worker gets no socket,
  token or other project mounts. Docker isolation is not a VM.
- Keep the private URL and `data/` out of version control. Saved Hugging Face
  tokens are plaintext with restricted permissions. Only use trusted weights.
  Use `PARANO_DATA` for a different data directory outside the checkout.
  Use one instance per Docker host. Stop other model servers first.

## Hardware

- **Linux AMD:** Vulkan via `/dev/dri/renderD128`. Tested on Radeon 8060S.
- **CPU:** set `PARANO_DEVICE=cpu`. Use a small model.
- **Linux NVIDIA / Windows NVIDIA:** experimental. Install the
  [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
  or [Docker Desktop with WSL2](https://docs.docker.com/desktop/features/gpu/).
  Set `PARANO_DEVICE=nvidia` and `PARANO_ENGINE` to a compatible CUDA
  llama-server image. GPU support and host paths have not been tested here.
- **Windows AMD:** no supported Docker Desktop GPU path in this release.
  Use native Linux or a separately managed inference endpoint.

For another OpenAI-compatible engine, set `PARANO_ENDPOINT` to its worker-reachable
base URL including `/v1`, then enable External engine in Advanced.
It must accept the model alias `local-gguf`. External inference needs networking;
local loading options do not reconfigure that server.

## Evidence

In the [historical Qwen4 comparison](docs/reference.md#qwen4-results),
Swift Heretic passed 28/40 zero-shot and 39/40 with the harness. Solver time
rose from 2.24 to 14.61 hours. Six tasks used self-grading. These scores
do not measure the new UI, its Direct chat mode, or Swift QUASAR.

[CLI and benchmark reference](docs/reference.md) · [Architecture](docs/design.md) · [Measurement and tests](docs/measurement.md)
