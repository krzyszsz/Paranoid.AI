# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/Paranoid.AI/2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)

**A local coding agent that checks its own work.**

Paranoid.AI downloads and installs your chosen model on demand.

In **Harness** mode, the model edits files and runs tests in
Docker. A separate review checks the evidence against your request and can
send the work back for another pass.

You can use **Direct** mode to skip the harness and get the response directly
from the model - still within Docker container isolation but without the
workflow for multi-stage quality control.

```mermaid
flowchart LR
    request([Request]) --> analyse[Analyse] --> plan[Plan] --> work[Work]
    work --> review{"Review the<br/>evidence"}
    review -->|Verified| report([Report])
    review -->|Gaps found| repair[Repair] --> work

    classDef check fill:#ffedd5,stroke:#ea8026,color:#7c2d12
    classDef done fill:#d1fae5,stroke:#10b981,color:#064e3b
    class review,repair check
    class report done
```

## Quick start

**Linux** · Docker Engine with BuildKit and Compose · [WSL2 or CPU](docs/setup.md#hardware)

Run one command where you want to create the `Paranoid.AI` folder.

**AMD (Vulkan)** · The default model needs **35 GB of disk and 40–50 GiB of available memory**.

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#5b0d97156589e15b3a164c8f7210a505056fe8d0 && cd Paranoid.AI && docker compose up --build
```

**NVIDIA (CUDA)** · Requires the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
The default Qwen4 preset targets 12 GiB VRAM plus 32 GiB system RAM and an SSD.

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#5b0d97156589e15b3a164c8f7210a505056fe8d0 && cd Paranoid.AI && docker compose -f compose.yaml -f compose.nvidia.yaml up --build
```

Already cloned the repo? Run just the `docker compose` part for your GPU.
Startup downloads no weights. Choose a preset and send your first prompt, or
download it ahead of time in **Manage models**. You can pause and resume in the chat.

Models, projects and chat history live in `./data` beside `compose.yaml`.
To use another directory, prefix your Compose command with `PARANOID_DATA=/path/to/data`.

Open the **private localhost link** printed in the terminal. If Docker runs on
another machine, run `ssh -N -L 8090:127.0.0.1:8090 user@server` locally and
open the same link. [Remote access and LAN sharing](docs/setup.md#network-access)

Try this in the default `sandbox` project:

> Write a Python tool that finds duplicate files by content. Test it with
> two identical files with different names and two different files with the
> same name. Show me the test results. Don't delete any files.

For your own code, put a copy in `data/projects/myproject` and enter
`myproject` under **Project**. The controller has Docker access. By default,
tools can change project files and use the Internet.
[Check permissions](docs/setup.md#access-and-isolation)

## Run without a browser

With Compose running, open a second terminal in the app folder. The CLI
defaults to Direct so scripts opt in to tools with `--harness`:

```bash
docker compose exec app python -m paranoid_ai --harness --project myproject --offline "Run the tests and investigate failures"
```

For cron, save [your settings](docs/setup.md#scheduled-jobs) in `data/daily.json`.
Use `-T` for a non-interactive run that prints only the final answer to stdout:

```bash
docker compose exec -T app python -m paranoid_ai --settings /data/daily.json "Check the build"
```

## Go further

[Model downloads](docs/setup.md#model-downloads) · [Host execution](docs/setup.md#optional-host-execution) · [Troubleshooting](docs/setup.md#troubleshooting) · [Architecture](docs/design.md)

Why **Paranoid.AI**? We're paranoid about quality. Even a passing test can
check the wrong thing.
