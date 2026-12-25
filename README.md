# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/Paranoid.AI/2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)

**A local coding agent that checks its own work.**

Paranoid.AI downloads and installs your chosen model on demand.

In **Harness** mode, the model edits files and runs tests in
Docker. A separate review checks the evidence against your request and can
send the work back for another pass.

**Direct** gives you one answer without tools or review. Both modes run
locally in Docker by default.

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

**Linux** · Docker Engine with BuildKit and Compose · [Set up Docker and your GPU on Linux or Windows](docs/setup.md#hardware)

Run one command where you want to create the `Paranoid.AI` folder.

**AMD (Vulkan)** · Allow 35 GB of disk for the default model and 48 GiB of available memory.

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#f76597e790ea6e9904dbaebca12174f75184c53e && cd Paranoid.AI && docker compose up --build
```

**NVIDIA (CUDA)** · [Enable Docker GPU access](docs/setup.md#hardware) first.
The default Qwen4 preset targets 12 GiB VRAM plus 32 GiB system RAM and an SSD.

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#f76597e790ea6e9904dbaebca12174f75184c53e && cd Paranoid.AI && docker compose -f compose.yaml -f compose.nvidia.yaml up --build
```

Already cloned the repo? Run just the `docker compose` part for your GPU.
Open the **private localhost link** printed in the terminal. If Docker runs on
another machine, run `ssh -N -L 8090:127.0.0.1:8090 user@server` locally and
open the same link. [Remote access and LAN sharing](docs/setup.md#network-access)

Choose a preset. The first prompt downloads the model, with pause and resume.
Try this in the default `sandbox` project:

> Write a Python tool that finds duplicate files by content. Test it with
> two identical files with different names and two different files with the
> same name. Show me the test results. Don't delete any files.

Models, projects and chat history live in `./data` beside `compose.yaml`.
To change that location, prefix the Compose command with `PARANOID_DATA=/path/to/data`.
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

## Reality check

Paranoid.AI doesn't connect to MCP servers or run custom hooks. You can
still [call the CLI](#run-without-a-browser) from a script when a build
fails or from cron to run checks overnight.

The [skills toolbox](docs/skills.md) offers optional advice, not installable
skill packages. Harness also trades speed for checks: planning, review
and repairs take extra model calls.

The priorities are Docker isolation by default and ready-to-use presets
for popular local models. The worker can still edit your selected project
and use the Internet unless you turn those permissions off.

## Go further

[Model downloads](docs/setup.md#model-downloads) · [Host execution](docs/setup.md#optional-host-execution) · [Troubleshooting](docs/setup.md#troubleshooting) · [Architecture](docs/design.md)

Why **Paranoid.AI**? We're paranoid about quality. Even a passing test can
check the wrong thing.
