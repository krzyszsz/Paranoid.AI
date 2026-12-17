# Paranoid.AI

[![From Docker Compose to a reviewed result in Paranoid.AI](docs/preview.gif)](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@3f970b5607dc90a7d007e9c2073946e6c8b70206/docs/demo.mp4)

**[Watch with sound · 30 seconds](https://cdn.jsdelivr.net/gh/krzyszsz/Paranoid.AI@3f970b5607dc90a7d007e9c2073946e6c8b70206/docs/demo.mp4)** · [Download MP4](https://raw.githubusercontent.com/krzyszsz/Paranoid.AI/3f970b5607dc90a7d007e9c2073946e6c8b70206/docs/demo.mp4)

**A local coding agent that checks its own work.**

In **Harness** mode, the model edits files and runs tests in
Docker. A separate review checks the evidence against your request and can
send the work back for another pass. **Direct** gives one answer without tools.

```text
Request → Analyse → Plan → Work → Review the evidence → Report
                            ↑              │
                            └── Repair ────┘
```

## Quick start

**Linux with AMD graphics** · Docker Engine with BuildKit and Compose ·
[NVIDIA, WSL2 or CPU](docs/setup.md#hardware)

The default model needs about **35 GB of disk and 40–50 GiB of available memory**.
To choose a smaller model before downloading, put `PARANOID_INSTALL=none`
immediately before `docker compose`.

Run this where you want to create the `Paranoid.AI` folder:

```bash
docker build -o Paranoid.AI -f docker/install.Dockerfile https://github.com/krzyszsz/Paranoid.AI.git#3f970b5607dc90a7d007e9c2073946e6c8b70206 && cd Paranoid.AI && docker compose up --build
```

Already cloned the repo? Run `docker compose up --build` instead.

Models, projects and chat history live in `./data` beside `compose.yaml`;
to mount another directory, run `PARANOID_DATA=/path/to/data docker compose up --build`.

Open the **private localhost link** printed in the terminal. Once the model
downloads, try this in the default `sandbox` project:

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
