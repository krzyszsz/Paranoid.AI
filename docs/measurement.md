# Verification and measurement

Use this guide for development, not installation. The [quick start](../README.md)
does not require a Python or JavaScript environment on the host.

## Tests

Use a clean Linux checkout with Docker Compose, Node 22 and npm.

```bash
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
docker compose build
docker run --rm --init --network none --security-opt label=disable \
  --user 1000:1000 -e HOME=/tmp --cap-drop ALL --entrypoint env \
  -v "$PWD:/src:ro" --tmpfs /src/runs --tmpfs /src/data \
  --tmpfs /src/frontend/node_modules -w /src paranoid-ai-worker \
  -u AGENT_IN_CONTAINER python -m pytest -p no:cacheprovider -q tests
```

This command disables SELinux labeling for the test container and masks local
runs and data. Use a checkout without credentials or personal files.
The controller image builds the same JS bundle
and runs the frontend unit tests. The local build makes the bundle available to
Playwright when running tests directly from the checkout.

- [Playwright tests](../tests/test_web_ui.py) use the real HTTP controller and
  temporary storage, with inference and Hugging Face responses simulated.
  The two-tab scenario closes a live WebSocket, checks the replacement
  connection, reloads during a run, stops from the mobile settings drawer and
  continues in a new task with the prior turns.
  They cover optional sign-in, access denial, replacement and removal of
  credentials, resumed downloads, split GGUF uploads, settings help, mobile
  layouts, attachments, both host approval modes and playback with captions. Persistence
  checks include cross-tab settings, damaged presets, UTF-8 transcript pages,
  import/export, reconnecting to a running job and scrolling while it writes.
  Restart checks replace the controller, rotate the link, resume a partial
  custom download and verify the requested byte offset. A separate test
  covers recovery from a rejected saved token using anonymous access.
- Verify port publishing without exposing a live service: run
  `docker compose config --format json` with and without `PARANOID_BIND=0.0.0.0`.
  The app's only published port should have `host_ip` matching the override
  or `127.0.0.1` by default.
- [Download tests](../tests/test_downloads.py) race first prompts, interrupt a
  real loopback HTTP response, verify byte ranges and hashes after retries,
  pause at the final handoff, and check that a restart never replays work.
- [Workspace integration tests](../tests/test_workspace.py) race simultaneous
  submissions, delay cancellation cleanup and check restart recovery. Real CLI
  subprocesses read both JSON files and stdin. Image tests inspect both outgoing
  model requests without using a GPU. A controlled download finishes during
  a library scan to check status consistency.
- [Runtime tests](../tests/test_runtime.py) inspect both model roles after
  reusing a project locally or switching to an external endpoint. They also
  simulate Docker inspection and removal errors, including a restart with
  a container still present, and check that the host key stays out of argv.
- The Python suite also tests both CLI entry points, phase contracts, autonomy
  during repairs, context, command checks, cancellation and Docker arguments.
  Host execution uses a scripted model and a disposable test directory. The test
  checks that a reviewed command can actually write outside its working directory.
  Consent, cancellation, tampering, expiry and replay have separate tests.
- The controller, solver and grading code have different trust boundaries.
  The worker image excludes the corpus, judge, profiles and test fixtures.

## Why change the analysis prompt?

A review of 144 prior Qwen4 Harness logs found one recurring mismatch. During
analysis, the model saw directions to inspect the workspace alongside a list
of tools that would only be usable later. In 24 runs it returned a tool request
instead of the required analysis object. The parser then had to ask again.
This is a protocol failure, not necessarily a failed final task.

| Log group | Runs | Model calls | Compaction calls | Runs with missing restatement | Largest estimated input |
|---|---:|---:|---:|---:|---:|
| Swift QUASAR | 39 | 1,020 | 150 | 5 | 48,294 |
| Other Qwen4 | 105 | 2,914 | 455 | 19 | 50,602 |

Counts use call starts, not heartbeat lines. Inputs are character-based
estimates. The logs did not establish repeated context overflow or show that
a larger thinking allowance would have prevented the problem. A wrong
interpretation of an interval boundary and a shell program that failed the
external caller's check were not evidence of a shared protocol issue.

[Analysis instructions](../feedback_agent/prompts.py) now ask for analysis of
the supplied evidence, put missing checks in `source_gaps`, and label tools
as later capabilities in [discovery](../feedback_agent/discovery.py).
Reviewers still require evidence. No task-specific fallback or answer parser
was added.

### Small checks, not benchmark scores

- Replayed the initial analysis turn only, using Swift QUASAR in Docker.
  Five previously affected transcripts and two controls were paired with
  the same sampling seed per pair. The first response passed the existing
  contract in **6/7 before and 7/7 after**. Each new request was 57 input tokens
  shorter. This selected sample tests format compliance, not solution accuracy.
- Ran two new offline projects end to end before and after. A Python function
  had to handle a one-pass iterable and reversed flags. A POSIX executable
  had to preserve empty arguments, spaces, newlines, backslashes and dashes.
  Separate network-disabled validation passed both artifacts on both versions.
  Model calls changed from 11 to 15 and 13 to 12, respectively. These checks
  do not show a speedup.
- Ran a third, unscored file-writing task through the publication launcher.
  Both modes passed an external byte comparison (5.2 seconds zero-shot,
  283.6 seconds Harness). Resuming left both result files byte-identical.
- Gave the separate local judge two notices with the same two requirements
  and the same complete internal plan. It passed the complete notice and
  failed the one missing an instruction, citing the omission. This checks the
  evidence path, not agreement with human grading across the suite.
- The frozen Vulkan build uses `bbad387`. Startup probes request a short
  integer reply and inspect draft/acceptance telemetry. These are compatibility
  checks, not throughput comparisons.

## Memory checks

### Interactive presets, 23 December 2026

The 8/12/16 GiB GPU targets share 32.04 GB of
[Qwen4 UD-IQ4_XS](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/main/UD-IQ4_XS)
at revision `3260a77`. Each Docker trial used llama.cpp `79513e8`, 32,768
context, F16 KV, a 512 MiB prompt cache, microbatch 256 and a 28 GiB
server limit with swap disabled. We used seed 7, temperature 1, top-k 20,
top-p 0.95 and a shorter 384-token thinking budget within 900 output tokens.
The app normally requests 2,048 thinking tokens. Both clients now send the
engine's `reasoning_budget_tokens` field. The old field left three writing
checks without a final answer at the 900-token limit.

The unscored dispatch check converted 18 orders to CSV, then requested a
different 18 from the same log. The prompts had 1,339 tokens each with
1,079 reused on the second request. Rates are server tokens/s, including
reasoning. Prefill counts newly processed tokens. The writing check used
a separate volunteer email. These are single runs with 500–594 output
tokens per response. Short requests can be slower. On a fresh server,
arithmetic decoded at 12–18 tokens/s on Vulkan and 32–43 on CUDA, rising to
36–51 and 40–91 respectively with the same prompt repeated.

| GPU and target (GiB) | MTP drafts | GPU peak GiB | Server peak GiB | CSV prefill first / follow-up | CSV decode first / follow-up | Writing decode |
|---|---:|---:|---:|---:|---:|---:|
| Radeon 8060S · 8 | 1 | 5.67 | 20.03 | 153 / 182 | 34.5 / 35.6 | 33.2 |
| Radeon 8060S · 12 | 1 | 8.94 | 0.90 | 201 / 198 | 35.3 / 30.3 | 32.6 |
| Radeon 8060S · 16 | 2 | 12.21 | 0.88 | 245 / 274 | 49.0 / 54.0 | 41.5 |
| RTX 4060 Ti · 8 | 1 | 6.48 | 18.48 | 286 / 242 | 45.8 / 48.1 | 46.3 |
| RTX 4060 Ti · 12 | 1 | 8.48 | 18.48 | 318 / 279 | 62.3 / 66.3 | 57.6 |
| RTX 4060 Ti · 16 | 2 | 11.98 | 18.50 | 347 / 385 | 88.0 / 94.1 | 69.0 |

Both backends lazily mapped the 10,986 MiB `per_layer_token_embd` table on
CPU with prefetch. Vulkan placed the first 36/28/20 layers' experts on the
host. The Radeon GPU column measures the increase in GTT plus VRAM on a
96 GB unified-memory machine. These counters overlap the server cgroup.
Only the Radeon 8 run started with cold model files. Warm cgroup peaks omit
most previously cached pages. CUDA kept all experts on the host with
3,070/5,118/8,702 MiB of GPU cache on a 16 GiB card. Its lazy shard was on
NVMe and the main file on ZFS. A 32 GiB host and physical 8/12 GiB cards
remain sizing targets. Allow headroom for the OS, workers and longer inputs.

With MTP off, CSV decode ranged from 19–20, 23–27 and 26–31 tokens/s on
Vulkan and about 46, 57 and 62 on CUDA. Increasing the 8 GiB CUDA cache
from 1,792 to 3,072 MiB improved CSV decode from about 33 to 46–48 with
MTP on. The larger cache gave similar writing speeds with MTP on or off.
All 24 arithmetic and CSV checks per backend across both MTP settings
matched exactly after trimming outer whitespace. In separate app checks
the CLI added Markdown to the correct number. Some emails included extra
commentary or an unsupported claim that an entrance was easiest to use.

In the real app, the first Gemma 4 E4B prompt resumed after a download
pause at 8 MiB. The final Direct checks answered correctly with GPU increases
of 4.73 GiB for E4B (198/267 MTP drafts accepted) and 17.93 GiB for Glimmer
(146/525 accepted, engine confirmed `draft-dflash2`). E4B's offline Harness
produced the exact 27-byte text file, including the newline. One run hit
a six-minute deadline. The final run took nearly 12 minutes and 76 calls.

### Earlier measurements

These are sizing checks on a 96 GB unified-memory Radeon 8060S, not a test
of a physically smaller machine. Start unloaded and run one Vulkan server at
a time in Docker, with swap disabled for the server. Sample the increase in
AMD GTT plus VRAM and the fall in Linux `MemAvailable` every 120–200 ms;
read the server cgroup's `memory.peak` before unloading. The counters
**overlap**; never add them. The server limit does not cover all GPU memory.
Cache residency and unrelated system activity affect both measurements.
Allow additional headroom for the OS and workers.

| Preset | Model | GPU allocation delta (GiB) | Server peak (GiB) | Available memory drop (GiB) |
|---|---|---:|---:|---:|
| Retired 8 | Qwen2.5 Coder 3B | 2.66 | 0.11 | 2.20 |
| Retired 12 | Qwen3.5 9B | 7.04 | 0.59 | 6.26 |
| 24 | Swift QUASAR Q3 on demand, cold | 19.14 | 18.96 | 19.57 |
| 24 | Swift QUASAR Q3 on demand, warm | 19.19 | 0.91 | 19.25 |
| Gemma | Gemma 4 31B QAT + MTP | 24.90 | 13.24 | 26.42 |
| 48 | Swift QUASAR Q4 | 25.58 | 29.18 | 34.73 |
| Heretic | Qwen4 Heretic v3 | 27.00 | 13.16 | 37.73 |

The older 8 and 48 measurements used two short requests. The new checks
include arithmetic, a Python expression, retrieval from about 7,450 tokens,
a follow-up with a shared prefix and a repeat of the first request. Gemma
used the existing local QAT file (a different revision from the current Hub
file) and the Q4_0 draft head. Both Gemma and Qwen3.5 matched all five
expected strings with preset budgets. Heretic returned correct content but
added Markdown in one reply. In a separate browser run we inspected Docker:
the Heretic worker had a temporary project, no mounts and only the internal
network. The weights were mounted read-only on the server.

### Swift on an SSD

With the pinned llama.cpp build, `--load-mode mmap --lazy-mode on` enables
lazy reads and prefetch for `per_layer_token_embd.weight` (10,986 MiB).
This is disk-backed embedding lookup, not speculative n-gram decoding, and
does not stream the entire network. The preset also limits context checkpoints
to two. For the following comparison use Swift Q4, 16,384 context, microbatch
256, a 256 MiB prompt cache, the five prompts above, seed 7, 384 thinking
tokens and an 800-token output ceiling. Speeds are the median of five server
decode rates, **not** end-to-end task speeds.

| Loading | MTP | GPU layers requested | GPU delta (GiB) | Available drop (GiB) | Tokens/s |
|---|---|---:|---:|---:|---:|
| Default | Yes | All | 22.86 | 33.05 | 80.7 |
| On demand | Yes | All | 22.47 | 22.28 | 76.0 |
| On demand | Yes | 32 | 17.72 | 18.43 | 54.2 |
| On demand | No | All | 21.77 | 21.37 | 43.9 |

Every configuration matched four strings and decorated the Python output.
On four further independent noisy prompts of about 13K tokens, both
default and on-demand Q4 matched only two strings exactly. These checks
cannot establish equivalent quality. In an offline Harness run to write and
test a small Python function, on-demand Q4 with all layers reached a
**24.62 GiB** drop, even with 16K context. It passed 10,001 independent
checks but spent 18 of 37 calls compacting history (941 seconds total).
This is why the 24 GiB option uses a smaller quantization and more context.

**24 GiB preset:** Swift Q3, 32,768 context, 256 microbatch, 512 MiB prompt
cache, three MTP drafts and all 42 layers on Vulkan. Both GGUF files had
zero resident pages before the cold start (checked with `fincore`). The
server was ready in 12.7 s cold and 4.9 s after restarting with the files
cached. The five requests at the preset budget yielded identical replies
both times (4/5 exact, one extra code fence), median 83.0 and 87.0 tokens/s.
Only 16.2 MiB of the 10.7 GiB second shard was resident after the first five.
After four more varied retrievals at 13K tokens each, it reached 2.2 GiB.
All four matched, as did two further cold-start retrievals with 29,373 and
29,515 input tokens and a server peak of 20.88 GiB. The noisy inputs used
an 800-token output limit. On a small machine, the OS may evict and reread
pages, reducing throughput.

The subsequent Q3 Harness check was interrupted by a machine reboot during
planning. It has no final result or reliable full-workflow peak. The cause
was not established by these tests. Treat this preset as experimental until
a sustained run finishes on a thermally stable machine.

## Frozen comparison

**Results pending.** The active series uses commit `b092a7a`, not a later
checkout with renamed images. Keep its checkout and images unchanged until
all submissions, independent grading and review are complete. The installer,
host handoff and UI are tested separately and are not measured by this series.

1. Check out the reviewed version, complete small calibration and memory
   checks, then build the images once. Do not mix interrupted development runs
   with the new series. Do not edit solver code, profiles, tasks or graders
   during measurement.
2. Install the exact weights in [model profiles](../feedback_agent/model_profiles.py)
   on the Linux Vulkan measurement host. [The download helper](../scripts/download_matrix.sh)
   covers Gemma 26B, Huihui, Original QUASAR, Glimmer and Gemma E4B. Use
   [the Qwen4 helper](../scripts/download_qwen4.sh) for Swift QUASAR, Heretic
   v3 and Original UD. Gemma 31B with its MTP head and Qwen3.8 27B are separate
   prerequisites. These helpers use [anonymous access or the saved read token](setup.md#when-a-download-needs-a-token)
   like the app, but put benchmark weights outside the app's model library.
3. With the GPU free, Docker, Python, jq and flock available, run
   `bash scripts/publication.sh`. Resume with the same command and the same
   images. The freeze file records source hashes and image IDs. Completed
   results, including failures, are retained. A mismatched freeze stops the run.
4. Inspect `runs/paranoid-release-40/grades.md`, each mode's `judged.json`,
   the raw results and any disputed verdicts before publishing a comparison.
   Never use the final grades to steer the solver during the series.

For the existing seven-model freeze only, run
`bash scripts/publication.sh --check-extension /path/to/frozen-checkout` from
the updated checkout. This checks the original images, files and profiles
without starting a server. Use `--extend` instead to resume. It creates a
separate launcher and fingerprint alongside the original freeze and reuses
the original workspaces, solver and judge. Install the additions first with
`bash scripts/download_matrix.sh --extra-only`.

Nine solvers each get the same [40 tasks](../benchmarks/suites.json) in both
modes, for 720 submissions. Swift and Original QUASAR and all three Gemmas use QAT
releases. Qwen3.8 high-thinking, Huihui and Heretic v3 use UD-Q4_K_XL, not
verified QAT. These eight request MTP. [Muse Glimmer 1.5](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF)
uses Meta's INT4 QAD with DFlash2, not MTP. [Gemma 4 E4B](https://huggingface.co/unsloth/gemma-4-E4B-it-qat-GGUF)
uses a 65,536-token context and 4,096 thinking tokens for this comparison;
the interactive simple-task preset uses 16,384 and 1,024. Each approach is limited to one plan
cycle with review and repair inside that cycle. Harness attempts use a
disposable Git workspace and the corpus's validation environment.

**Zero-shot** means one generation with the task, starting files and a JSON
file-delivery contract. No tools, planning loop or repairs. The app's Direct
chat uses a single user message without the benchmark file contract.
**Harness** is timed through the workflow. Elapsed time excludes server
startup, independent post-validation and judging.

There are 34 executable checks and six open-ended rubrics per mode. The latter
are judged only after the solvers unload, using one separate Qwen4 Original
UD-Q4_K_XL model at temperature zero. It sees the task, rubric, bounded
artifacts and validation evidence, not the solver label, workflow transcript
or internal runbook. Invalid verdicts are retried; unsupported verdicts stop
grading. A failed submission is a failure, not an opportunity for repair.
Raw results remain separate from judged results. The judge shares a model
family with several solvers and artifacts may reveal identity, so these grades
are less objective than executable checks.
