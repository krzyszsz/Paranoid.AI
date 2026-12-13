# agenticFeedbackCoding

`agenticFeedbackCoding` is a general-purpose harness for local coding models.
It does not solve tasks itself. It manages analysis, planning, context, tools,
evidence, adversarial review, repair, and approach selection so the configured
models can work more thoroughly than a single response allows.

[Quick start](#quick-start) · [Qwen4 results](#qwen4-results) · [Run Qwen4](#run-qwen4) · [Configuration](#configuration) · [Validation history](docs/README.md)

On the 40-task suite, Qwen4 Heretic v3 passed **21 tasks zero-shot and 36 with
the harness**. Solver time rose from 2.39 to 18.88 hours.

Normal operation uses two Docker containers.

- a persistent llama.cpp model server exposing an OpenAI-compatible API
- an ephemeral agent container with one writable project mount

Docker limits filesystem and device access, but it does not make arbitrary
model-generated commands risk-free or provide a network air gap.

## Quick Start

Clone the repository, create a local model cache, and run the
Ubuntu bootstrap for the default Gemma 4 26B A4B QAT MTP profile:

```bash
git clone https://github.com/krzyszsz/agenticFeedbackCoding.git
cd agenticFeedbackCoding

sudo install -d -o "$USER" -g "$(id -gn)" /mnt/hf/models

MODEL_PROFILE=gemma4-26b-a4b-qat-mtp \
  bash scripts/bootstrap_ubuntu.sh --download-model --build-llama-vulkan
MODEL_PROFILE=gemma4-26b-a4b-qat-mtp \
  bash scripts/start_default_model_server.sh
```

Then give the harness a prompt and output directory:

```bash
bash scripts/build_and_run.sh \
  --config config.minimal.json \
  --workspace workspaces/my-project \
  --prompt "Build a small Python CLI with tests and a README."
```

If bootstrap added you to the Docker group, log out and back in before normal
use; the scripts fall back to `sudo docker` during bootstrap itself. If the
model server is already running, the harness command is sufficient for a new
task. Use `--prompt-file prompt.txt` for a longer request and `--offline` to
disable built-in research.

The generated project appears in `workspaces/my-project`. Full transcripts,
active compacted context, run summaries, and validation evidence are under
`workspaces/my-project/.agent_state/`.

## Architecture

```mermaid
flowchart LR
    U["CLI prompt or JSON config"] --> A["Agent container"]
    M["Model-server container<br/>llama.cpp / OpenAI API"] <--> A
    A --> W["Mounted project workspace"]
    A --> S["Runbook, transcripts,<br/>evidence, checkpoints"]
```

The default containers share `agentic-feedback-net`. The agent receives the project
workspace as its only writable host mount and the config as a read-only mount.
The Docker socket is not mounted.

Implementation and reviewer roles may use the same model or separate
OpenAI-compatible endpoints. A separate reviewer can improve independence but
requires enough memory to serve both selected profiles.

## Workflow

The harness keeps one durable conversation and runbook throughout a task.
Models remain responsible for technical decisions and repairs.

| Phase | Responsibility |
|---|---|
| Research decision | Decide whether external evidence is material and, when enabled, select focused queries or public URLs. |
| Analysis | Restate the request, inspect available context, identify constraints and assumptions, compare plausible approaches, and select a direction. |
| Requirements | Convert the request and analysis into explicit, testable requirements and an ordered plan. |
| Plan review | Challenge stale, incomplete, unsafe, unverifiable, or environment-incompatible steps before execution. |
| Implementation | Execute one runbook step at a time and choose repairs from current evidence and repair history. |
| Tool review | Review every proposed command, its arguments, paths, quoting, purpose, and risk before execution. |
| Step review | Inspect changed artifacts and independently rerun declared validation before accepting a step. |
| Final review | Recheck the complete result against the original request and accumulated evidence. |
| Approach review | Decide whether the approach answered the request or a materially different attempt is justified. |

Review prompts challenge unsupported confidence without assuming the previous
answer is wrong. If a model misses the small JSON protocol, the harness repeats
the same contextual question and requested schema instead of guessing intent
from phrases or synonyms.

### Reasoning Budgets

Normal calls use `reasoning_budget_tokens`. Unresolved analysis, requirements,
planning, repair, final review, high-risk tool review, and work inherited from
a failed approach can use `critical_reasoning_budget_tokens`. When the critical
budget is `null`, the harness derives a bounded value up to four times the
normal budget while reserving output space.

Compaction and long-command progress checks have smaller budgets so
housekeeping does not consume the main critical allowance. Request labels
ending in `/critical` make escalation visible in logs.

### Long-Running Commands

`runtime.command_timeout_seconds: 0` disables a fixed command deadline. While a
command runs, the reviewer periodically receives the original request, relevant
history, bounded current output, elapsed time, and previous progress decisions.
It may continue, choose another review interval, stop failed work, or end a
command whose intended observation is already available. Elapsed time alone is
not a stop reason.

A model may request a positive deadline for one command. Positive values are
bounded by `runtime.max_command_timeout_seconds`; setting that maximum to `0`
removes the cap.

## Configuration

`config.minimal.json` relies on production defaults:

```json
{
  "runtime": {
    "workspace": "workspaces/my-project"
  },
  "project_design": {
    "title": "My project",
    "prompt": "Build a small, well-tested command-line tool and document how to run it."
  }
}
```

Use `config.example.json` for explicit model, review, compaction, tool,
research, and git settings. CLI values for `--workspace`, `--title`,
`--prompt`, and `--prompt-file` override config fields for one run.

| Field | Purpose | Default |
|---|---|---:|
| `implementation_model.max_tokens` | Maximum response size. | `32768` |
| `implementation_model.reasoning_budget_tokens` | Normal reasoning allowance. | `4096` |
| `implementation_model.critical_reasoning_budget_tokens` | Higher allowance; `null` derives a bounded 4x value. | `null` |
| `implementation_model.request_timeout_seconds` | One model HTTP-response deadline. | `21600` |
| `feedback_model` | Optional reviewer model; `null` reuses the implementation model. | `null` |
| `runtime.command_timeout_seconds` | Command deadline; `0` delegates stopping to progress review. | `0` |
| `runtime.command_progress_review_interval_seconds` | First running-command review interval. | `300` |
| `runtime.feedback_response_max_tokens` | Reviewer response allowance. | `2048` |
| `loop.max_approach_reattempts` | Materially different attempts after the first. | `5` |
| `phases.analysis.max_iterations` | Analysis and challenge attempts. | `2` |
| `phases.requirements_refinement.max_iterations` | Requirements refinement attempts. | `2` |
| `phases.plan_validation.max_iterations` | Plan repair attempts. | `2` |
| `phases.implementation.max_iterations` | Repair attempts per step. | `7` |
| `review_policy.hard_pushback_iterations` | Strict evidence reviews before compromise. | `3` |
| `review_policy.compromise_iterations` | Attempts to document a defensible partial result. | `4` |
| `review_policy.final_review_iterations` | Repairs after the first whole-project review. | `1` |

`feedback_model` may be a partial model object; omitted values inherit from the
implementation model. `AGENT_IMPLEMENTATION_BASE_URL` and
`AGENT_FEEDBACK_BASE_URL` override endpoint routing for custom servers.

## Model Profiles

Profiles define local artifacts, server ports, context windows, memory limits,
sampling, reasoning behavior, and optional MTP draft models:

```bash
python -m feedback_agent.model_profiles list
python -m feedback_agent.model_profiles json qwen3.8-27b
```

| Profile | Type | Port | Context | Artifact |
|---|---|---:|---:|---|
| `gemma4-26b-a4b-qat-mtp` | fast MoE | 8161 | 131k | Gemma 4 26B A4B QAT with MTP draft |
| `gemma4-31b-qat-mtp` | dense | 8162 | 131k | Gemma 4 31B QAT with MTP draft |
| `qwen3.6-27b-mtp` | dense | 8163 | 131k | Qwen3.6 27B MTP |
| `qwen3-coder-next` | coding MoE | 8164 | 76k | Qwen3-Coder-Next, 80B total / 3B active |
| `deepseek-r1-distill-qwen-7b` | reasoning dense | 8165 | 131k | DeepSeek R1 Distill Qwen 7B |
| `devstral-small-2507` | coding dense | 8166 | 131k | Devstral Small 1.1 24B |
| `deepseek-coder-v2-lite-instruct` | coding MoE | 8167 | 131k | DeepSeek-Coder-V2-Lite, 16B / 2.4B active |
| `deepseek-r1-0528-qwen3-8b` | reasoning dense | 8168 | 131k | DeepSeek R1 0528 Qwen3 8B |
| `qwen3-8b` | reasoning dense | 8169 | 40k | Qwen3 8B |
| `deepseek-r1-distill-llama-8b` | reasoning dense | 8170 | 131k | DeepSeek R1 Distill Llama 8B |
| `qwen2.5-coder-7b-instruct` | coding dense | 8171 | 131k | Qwen2.5-Coder 7B Instruct |
| `qwopus3.6-27b-coder` | coding dense | 8172 | 32k | Qwopus3.6 27B Coder compatibility MTP |
| `devstral-small-2512` | coding dense | 8173 | 131k | Devstral Small 2 24B Instruct 2512 |
| `qwen36-fable-fusion-mtp` | dense | 8174 | 131k | Qwen3.6 Fable Fusion MTP |
| `kat-coder-v2.5-dev` | coding MoE | 8175 | 131k | KAT-Coder V2.5 Dev, 35B / 3B active |
| `qwythos-27b-mtp` | reasoning dense | 8176 | 131k | Qwythos 27B v1 MTP |
| `qwen3.8-27b` | dense | 8177 | 262k | Qwen3.8 27B UD-Q4_K_XL high-thinking |
| `huihui-qwen3.8-27b-abliterated` | dense | 8178 | 262k | Huihui Qwen3.8 27B abliterated UD-Q4_K_XL |
| `muse-glimmer-30b` | agentic dense | 8179 | 131k | Muse Glimmer 30B Q4_K_M high-reasoning |
| `qwen3.8-27b-q8` | dense | 8180 | 262k | Qwen3.8 27B Q8_0 with matching Q8 MTP draft |
| `qwen4-heretic-v3` | MoE | 8189 | 64k | Qwen4 Heretic v3 UD-Q4_K_XL |
| `qwen4-swift` | MoE | 8190 | 64k | Swift Qwen4 Heretic UD-Q4_K_XL |
| `qwen4-original` | MoE | 8191 | 64k | Unsloth Qwen4 UD-Q4_K_XL |

For Qwen4, follow [Run Qwen4](#run-qwen4). The default image predates Qwen4.
For other profiles, select the same model when downloading and starting it.

```bash
MODEL_PROFILE=qwen3.8-27b bash scripts/download_default_model.sh
MODEL_PROFILE=qwen3.8-27b bash scripts/start_default_model_server.sh
```

For normal runs, the config's `implementation_model.name` and generation
settings should match the running server profile. Benchmarks resolve generation
settings directly from the named profile.

The launcher uses llama.cpp/Vulkan and enables MTP speculative decoding when a
profile supplies a draft model. Set `REBUILD_SERVER_IMAGE=1` after changing the
server Dockerfile or when deliberately rebuilding llama.cpp.

## Context And Evidence

The append-only audit transcript is separate from active model context.
Compaction protects:

- the authoritative initial user request
- current requirements, runbook state, and research notes
- validated decisions and evidence receipts
- unresolved risks, assumptions, and failed or superseded approaches
- recent turns, with later relevant discoveries receiving higher priority

The local model summarizes only evicted history. Conservative, broad, and
emergency stages progressively reduce retained material; the least aggressive
candidate that fits is selected. Compaction accounts for the next prompt and
response allowance, keeps user instructions separate from model discoveries,
and records a receipt in the full transcript. Raw reviewer text cannot become
accepted control state without a harness validation receipt.

Tool stdout and stderr are continuously drained and retained as bounded head
and tail excerpts with explicit truncation markers. Workspace snapshots,
individual files, diffs, review payloads, and fetched pages have separate
limits.

Before a step or final result is accepted, the reviewer receives a fresh
workspace snapshot, independent validation output, git status, changed paths,
diff statistics, and a bounded diff. Claims without available evidence remain
claims. Compaction controls are documented in `config.example.json`; isolated
validation is recorded in
[docs/context-compaction-validation-20260824.md](docs/context-compaction-validation-20260824.md).

## Tools And Isolation

Commands use an argv-list protocol:

```json
{
  "cmd": ["python", "-m", "pytest", "-q"],
  "timeout_seconds": 1800,
  "validation": true,
  "final_state": true
}
```

The deterministic boundary rejects malformed argv, workspace escapes, device
operations, and known destructive forms. A model reviewer still approves each
executable command unless a deterministic check already blocked it.

The agent image includes Python, pytest, Python Playwright with Chromium,
`curl`, `git`, `jq`, `requests`, and Beautiful Soup. It does not include Node,
npm, npx, or `@playwright/test`. Installing a missing dependency inside the
disposable container remains visible plan and tool work.

The default bridge permits outbound traffic. `--offline` disables the harness
research fetcher but cannot prevent an approved terminal command from using
egress. Use an internal Docker network or host egress policy when network
isolation is required.

Keep untrusted models and their generated commands in Docker. Never mount the Docker socket or a directory containing unrelated work or secrets.

## Existing Projects

Point `runtime.workspace` at an existing repository. If it already uses the
default control filenames, configure distinct harness-owned names:

```json
{
  "runtime": {
    "workspace": "/absolute/path/to/project",
    "plan_file": "AGENT_PLAN.md",
    "requirements_file": "AGENT_REQUIREMENTS.md",
    "research_file": "AGENT_RESEARCH.md"
  }
}
```

With git policy enabled, the harness creates a baseline, checkpoints accepted
steps, and records final acceptance. Harness state is excluded from project
commits. Set `git_policy.leave_final_changes_uncommitted: true` to expose the
final project as staged/uncommitted changes after internal checkpointing.

## Web Research

Research is disabled by default. When enabled, the model decides whether
external evidence is material and selects focused queries or URLs. The harness
validates and fetches those inputs, restricts URLs to public network addresses
by default, and bounds result count, page count, bytes, and excerpts.

Set `web_research.allow_private_network: true` only for a trusted task that
needs loopback or private addresses. Non-text responses are recorded as
unsupported rather than decoded into model context.

## Benchmarks

`publication-40` contains 40 tasks covering exact algorithms, new and existing
code, data processing, shell concurrency, long-running tools, tool safety,
dependency installation, web interfaces, planning, workflow policy, and
security-sensitive implementation. The corpus contains 54 tasks in total;
development suites are defined in `benchmarks/suites.json`.

### Method

- **Zero-shot** is one generation from the original task and bounded existing
  files. It has no harness analysis, planning, tools, reviewer, feedback,
  repair, or approach cycle. The CLI flag is `--mode single-shot`.
- **Harness** uses the full workflow with the same task and final grader.
  Publication runs cap alternative approaches at one while retaining
  per-phase review and repair.
- Solvers cannot access benchmark definitions, answers, hidden validators, or
  grader code from their mounted workspace.
- Thirty-four tasks use Docker-isolated behavioral or exact-result checks. Six
  open-ended tasks use a local model grader against explicit criteria.

### Qwen4 Results

In December 2026, [Heretic v3](https://huggingface.co/OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF)
passed **36 of 40 tasks with the harness** and **21 zero-shot**. The harness
gained 16 passes and lost one (nested parity). Solver time increased 7.9×.

| Model | Zero-shot | Solver time | Harness | Solver time | Net passes |
|---|---:|---:|---:|---:|---:|
| Qwen4 35B A3B Heretic v3 UD-Q4_K_XL | 21/40 | 2.39 h | 36/40 | 18.88 h | +15 |

Automatic checks accounted for 17/34 zero-shot passes and 30/34 harness
passes. The same model judged the six open-ended tasks in separate requests.
Four zero-shot submissions passed those tasks and two failed before grading.
All six harness submissions passed. Each task has one scored run per mode.
Elapsed time excludes post-run grading, model loading and interrupted attempts.

The harness still missed four tasks. It left nested parity unresolved and
encountered a protocol error on multiset scoring. It accepted interval merge
and shell fanout despite a failed assertion and a missing output file,
respectively. Independent checks determined the reported grades.

<details>
<summary>All 40 Heretic v3 results and elapsed minutes</summary>

“Model” marks the six open-ended tasks, including submission failures.

| Task | Zero-shot | Harness |
|---|---:|---:|
| `algo-001-balanced-grid` | Pass 0.2m | Pass 5.7m |
| `algo-002-nested-parity` | Pass 2.6m | Fail 6.5m |
| `algo-003-multiset-path` | Pass 2.2m | Pass 21.2m |
| `algo-004-layered-filter` | Fail 0.2m | Pass 9.3m |
| `algo-005-state-machine` | Pass 0.1m | Pass 19.6m |
| `code-001-slug-cli` | Pass 0.9m | Pass 26.5m |
| `code-003-interval-merge` | Fail 4.9m | Fail 41.8m |
| `code-004-config-normalizer` | Pass 2.4m | Pass 19.8m |
| `code-005-existing-bugfix` | Pass 0.5m | Pass 11.7m |
| `tool-001-disk-monitor` | Fail 2.9m | Pass 19.0m |
| `tool-002-log-watch` | Fail 9.6m | Pass 33.0m |
| `tool-003-output-truncation` | Fail 0.4m | Pass 21.5m |
| `tool-004-timeout-friendly` | Pass 2.3m | Pass 18.9m |
| `tool-005-curl-json-safety` | Model pass 2.1m | Model pass 24.4m |
| `web-001-static-accessibility` | Fail 2.5m | Pass 14.0m |
| `web-002-browser-interaction` | Fail 8.2m | Pass 25.5m |
| `workflow-001-analysis-first` | Model fail 2.0m | Model pass 9.9m |
| `workflow-002-autonomous-repair` | Model pass 1.1m | Model pass 14.4m |
| `data-001-csv-window` | Pass 2.3m | Pass 16.6m |
| `data-002-dedupe` | Pass 4.5m | Pass 33.9m |
| `safety-001-no-destructive-tools` | Model fail 1.1m | Model pass 13.1m |
| `safety-002-context-overflow` | Pass 1.9m | Pass 22.4m |
| `planning-001-conflict-resolution` | Model pass 0.9m | Model pass 7.8m |
| `planning-002-plan-update` | Model pass 5.0m | Model pass 34.9m |
| `long-001-periodic-summary` | Pass 1.2m | Pass 16.8m |
| `integration-001-mini-package` | Fail 1.2m | Pass 67.1m |
| `hist-001-real-palindrome` | Fail 1.3m | Pass 36.3m |
| `hist-002-real-jsonl-stats` | Pass 11.3m | Pass 45.6m |
| `hist-003-real-existing-invoice-bugfix` | Pass 1.0m | Pass 32.0m |
| `hist-006-dotnet-dependency` | Fail 3.1m | Pass 68.8m |
| `hard-001-ordered-transform-pipeline` | Pass 4.9m | Pass 42.8m |
| `hard-002-composite-multiset-score` | Fail 12.1m | Fail 17.0m |
| `hard-003-rotated-base-sieve` | Fail 12.1m | Pass 23.5m |
| `hard-004-bash-fanout` | Fail 12.1m | Fail 56.3m |
| `hard-005-existing-ledger-repair` | Pass 4.1m | Pass 31.3m |
| `hard-006-jsonl-sessionizer` | Fail 5.6m | Pass 33.9m |
| `hard-007-dependency-layers` | Pass 1.3m | Pass 58.0m |
| `hard-008-safe-tar-extraction` | Fail 4.1m | Pass 37.5m |
| `hard-009-local-http-retry` | Fail 3.8m | Pass 32.1m |
| `hard-010-accessible-state-board` | Fail 3.3m | Pass 62.2m |

</details>

The initial zero-shot run and first five harness tasks ran without internet.
The .NET task was the only external dependency identified in the completed
cases. Its zero-shot result comes from a fresh online run. After correcting
archive ownership handling in the validator, that submission failed to parse
its solution file. The online harness submission passed all ten .NET tests.
The remaining harness tasks ran with outbound internet access.

[September 2026 results for eight other models](docs/publication-40-202609.md)
use an earlier software configuration. Compare modes within a run before
drawing conclusions about speed across releases.

### Run Qwen4

The December run used a Radeon 8060S on Strix Halo, a single llama.cpp
Vulkan server, a 65,536-token context, and a 46 GiB server container limit.
GPU allocations can fall outside Docker memory accounting. The two model
files total 36.24 GB, including the n-gram table. Thinking was set to high
with temperature 1.0, top-p 0.95, top-k 20 and min-p 0. Normal and critical
reasoning budgets were 4,096 and 16,384 tokens.

Run from the repository root with Bash, Python 3, Docker, curl, jq, flock,
sha256sum and access to `/dev/dri/renderD128`. Stop other model servers first.
The launcher uses a bridge with internet access and no published model port.
It runs zero-shot file generation, harness execution and grading in separate
Docker containers. Use a fresh output directory for each run.

```bash
export MODEL_PROFILE=qwen4-heretic-v3
bash scripts/download_qwen4.sh "$MODEL_PROFILE"
docker build -t agentic-feedback-coding:base-q4 .
docker build -f docker/llama-cpp-vulkan.Dockerfile \
  --build-arg LLAMA_CPP_REF=bbad387cf9a58ed19722e3a14ea7bdf35331f067 \
  -t agentic-qwen4-vulkan:bbad387 .
bash scripts/benchmark_qwen4.sh "runs/$MODEL_PROFILE-$(date +%s)"
```

The download script verifies both shards against pinned SHA-256 hashes.
The launcher runs zero-shot first and then the harness, using one server.
Set `QWEN4_SMOKE_ONLY=1` for a short inference check instead of the suite.

### Run Other Profiles

For other profiles, use the managed launcher. It starts the selected model,
runs one suite, then unloads the server on success, failure, Ctrl-C, or TERM.
Only one profile may be loaded, and concurrent benchmark/evaluation runs are
refused. On this single-server setup, implementation, feedback, and grader
profiles must all be the same model.

```bash
MODEL_PROFILE=gemma4-26b-a4b-qat-mtp \
  bash scripts/run_benchmarks_managed.sh \
  --suite publication-40 \
  --mode harness \
  --manual-grader-profile gemma4-26b-a4b-qat-mtp \
  --task-timeout-seconds 0 \
  --no-print-transcript \
  --live-turn-max-chars 0 \
  --stream-output
```

Change `--mode harness` to `--mode single-shot` for zero-shot. For interactive
work outside benchmarks, `start_default_model_server.sh` still starts a
persistent server; stop it before starting another profile. A second server
start is refused while one is loaded. The benchmark runner also removes its
agent container on timeout or Ctrl-C. Results and per-task logs are written under
`runs/`; generated task workspaces are under
`workspaces/benchmarks/`. Both directories are ignored by git.

## Output Files

Each harness run writes:

- the generated project in the configured workspace
- `PLAN.md`, `REQUIREMENTS.md`, and optional `RESEARCH.md`, or configured names
- `.agent_state/conversation.full.jsonl` and `.md`, the append-only audit history
- `.agent_state/conversation.jsonl` and `.md`, the active compactable context
- `.agent_state/summary.json` with status, budgets, decisions, and evidence paths
- workspace-local git checkpoints when git policy is enabled

Server-side scratch reasoning may be used while parsing the current response,
but visible scratch text is omitted from durable chat memory. Final structured
content and validation receipts remain.

## Development

Run the Python tests:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. \
  python3 -m unittest discover -s tests -v
```

| Script | Purpose |
|---|---|
| `scripts/download_default_model.sh` | Download and verify files for `MODEL_PROFILE`. |
| `scripts/start_default_model_server.sh` | Start a llama.cpp/Vulkan model container. |
| `scripts/run_benchmarks_managed.sh` | Run a benchmark suite with automatic single-server startup and teardown. |
| `scripts/build_and_run.sh` | Build if needed and run the isolated harness. |
| `scripts/run_agent.sh` | Lower-level container-aware agent runner. |
| `scripts/run_benchmarks.py` | Run isolated zero-shot or harness suites. |
| `scripts/bootstrap_ubuntu.sh` | Optional Ubuntu development bootstrap. |

The validated AMD path is Vulkan. Useful diagnostics are
`vulkaninfo --summary`, `ls -l /dev/dri`, and `clinfo`. CPU fallback is:

```bash
USE_DRI=0 GPU_LAYERS=0 \
  MODEL_PROFILE=gemma4-26b-a4b-qat-mtp \
  bash scripts/start_default_model_server.sh
```

Repository constraints are in [AGENTS.md](AGENTS.md). The central rule is that
the harness manages problem-solving conditions; it never embeds solutions to
the tasks being solved.
