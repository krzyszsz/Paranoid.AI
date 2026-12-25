# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/Paranoid.AI/2ac5d8b04143d179ca3fb37e255a912c482114cf/docs/demo.mp4)

**A local coding agent that checks its own work.**

Paranoid.AI downloads and installs your chosen model on demand.

In **Harness** mode, the model edits files and runs tests. A separate
review checks the evidence against your request and can send the work
back for another pass.

For a single answer without tools, choose **Direct**. **Direct + tools**
lets the model run checked commands and act on the results without a formal
plan or final review. All three modes run locally in Docker by default.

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

Run the command for your GPU in the directory where you want to create
the `Paranoid.AI` folder. If you've already cloned the repo, run just the
`docker compose` part from the repo root.

**AMD (Vulkan)** · Allow 35 GB of disk space and 48 GiB of available memory for the default model.

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#9e3985f669158f8b04f69a7119a71c83a03737ce && cd Paranoid.AI && docker compose up --build
```

**NVIDIA (CUDA)** · [Enable Docker GPU access](docs/setup.md#hardware) first.
The default Qwen4 preset is designed for 12 GiB of VRAM, 32 GiB of system RAM and an SSD.

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#9e3985f669158f8b04f69a7119a71c83a03737ce && cd Paranoid.AI && docker compose -f compose.yaml -f compose.nvidia.yaml up --build
```

Open the **private localhost link** printed in the terminal. If Docker runs
on another machine, run `ssh -N -L 8090:127.0.0.1:8090 user@server` locally
before opening the link. [Remote access and LAN sharing](docs/setup.md#network-access)

Choose a preset and try this prompt in the default `sandbox` project.
If the model isn't installed yet, your first prompt starts the download,
which you can pause and resume.

> Write a Python tool that finds duplicate files by content. Test two cases:
> identical files with different names and different files with the same name.
> Show me the test results, but don't delete any files.

Models, projects and chat history live in `./data` beside `compose.yaml`.
To change that location, prefix the Compose command with `PARANOID_DATA=/path/to/data`.

To work on your own code, copy it into `data/projects/myproject` and enter
`myproject` under **Project**. The controller has Docker access, and by
default the worker can edit project files and use the Internet.
[Check permissions](docs/setup.md#access-and-isolation)

## Run without a browser

With Compose running, open a second terminal in the app folder. The CLI
defaults to Direct. Add `--direct-tools` for terminal access or `--harness`
for the full workflow:

```bash
docker compose exec app python -m paranoid_ai --harness --project myproject --offline "Run the tests and investigate failures"
```

For cron, save [your settings](docs/setup.md#scheduled-jobs) in `data/daily.json`
and use `-T` to run without an interactive terminal. This command prints
only the final answer to stdout:

```bash
docker compose exec -T app python -m paranoid_ai --settings /data/daily.json "Check the build"
```

## Reality check

Paranoid.AI doesn't connect to MCP servers or run custom hooks, but you
can mimic some hooks by [calling Harness from the CLI](#run-without-a-browser)
on a cron schedule.

The [skills toolbox](docs/skills.md) offers optional guidance rather than
installable skill packages. Harness also trades speed for extra checks:
planning, reviewing evidence and making repairs all take additional model calls.

Paranoid.AI prioritizes ready-to-use presets for popular local models and
Docker isolation by default. Even inside Docker, the worker can edit your
selected project and use the Internet unless you turn those permissions off.

## Go further

[Model downloads](docs/setup.md#model-downloads) · [Host execution](docs/setup.md#optional-host-execution) · [Troubleshooting](docs/setup.md#troubleshooting) · [Architecture](docs/design.md)

Why **Paranoid.AI**? We're paranoid about quality because even a passing
test can check the wrong thing.
