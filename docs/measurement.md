# Verification and measurement

Use this guide for development, not installation. The [quick start](../README.md)
does not require a Python or JavaScript environment on the host.

## Tests

From a clean Linux checkout with Docker Compose, Node 22 and npm:

```bash
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
docker compose build
docker run --rm --init --user 1000:1000 -e HOME=/tmp --cap-drop ALL --entrypoint env -v "$PWD:/src:ro" --tmpfs /src/data --tmpfs /src/frontend/node_modules -w /src paranoid-ai-worker -u AGENT_IN_CONTAINER python -m pytest -p no:cacheprovider -q tests
```

Use a suitable shared container label on SELinux. Use a checkout without
credentials or personal files. The controller image builds the same JS bundle
and runs the frontend unit tests. The local build makes the bundle available to
Playwright when running tests directly from the checkout.

- [Playwright tests](../tests/test_web_ui.py) use the real HTTP controller and
  temporary storage, with inference and Hugging Face responses simulated.
  They cover optional sign-in, access denial, replacement and removal of
  credentials, resumed downloads, split GGUF uploads, settings help, mobile
  layouts, attachments, host handoff and playback with captions. Persistence
  checks include cross-tab settings, damaged presets, UTF-8 transcript pages,
  import/export, reconnecting to a running job and scrolling while it writes.
- Verify port publishing without exposing a live service: run
  `docker compose config --format json` with and without `PARANOID_BIND=0.0.0.0`.
  The app's only published port should have `host_ip` matching the override
  or `127.0.0.1` by default.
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
- The Vulkan build is pinned to `bbad387`. Startup probes request a short
  integer reply and inspect draft/acceptance telemetry. These are compatibility
  checks, not throughput comparisons.

## Memory checks

Run only one inference server on the Radeon 8060S at a time. Managed Direct
and Harness use the same `min_p=0` sampling floor. Start from an
unloaded baseline, load each preset and make two short Direct requests in
Docker. Sample the increase in AMD GTT plus VRAM and the fall in Linux
`MemAvailable` every 200 ms; read the server's cgroup v2 `memory.peak` before
unloading it. These counters **overlap** on unified memory. Do not add them.
They are not guarantees for long prompts, concurrent tools or discrete GPUs.

| Preset | Model | GPU allocation delta (GiB) | Server peak (GiB) | Available memory drop (GiB) |
|---|---|---:|---:|---:|
| 8 | Qwen2.5 Coder 3B | 2.66 | 0.11 | 2.20 |
| 12 | Qwen2.5 Coder 7B | 6.35 | 0.21 | 5.28 |
| 24 | Qwen2.5 Coder 14B | 14.60 | 0.12 | 13.80 |
| 48 | Swift QUASAR | 25.58 | 29.18 | 34.73 |

Only the 3B model missed 23 times 17, answering 411 instead of 391.
For `''.join(sorted(set('data')))`, Swift returned `adt`. The 3B model added
quotes around the right characters, the 7B model returned `'data'` and the
14B model returned `adat`. These checks measure fit, not general quality.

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
   covers Gemma 26B, Huihui and Original QUASAR. Use
   [the Qwen4 helper](../scripts/download_qwen4.sh) for Swift QUASAR, Heretic
   v3 and Original UD. Gemma 31B with its MTP head and Qwen3.8 27B are separate
   prerequisites. These helpers use [anonymous access or the saved read token](../README.md#when-a-download-needs-a-token)
   like the app, but put benchmark weights outside the app's model library.
3. With the GPU free, Docker, Python, jq and flock available, run
   `bash scripts/publication.sh`. Resume with the same command and the same
   images. The freeze file records source hashes and image IDs. Completed
   results, including failures, are retained. A mismatched freeze stops the run.
4. Inspect `runs/paranoid-release-40/grades.md`, each mode's `judged.json`,
   the raw results and any disputed verdicts before publishing a comparison.
   Never use the final grades to steer the solver during the series.

Seven solvers each get the same [40 tasks](../benchmarks/suites.json) in both
modes, for 560 submissions. Swift and Original QUASAR and both Gemmas use QAT
releases. Qwen3.8 high-thinking, Huihui and Heretic v3 use UD-Q4_K_XL, not
verified QAT. All seven request MTP. Each approach is limited to one plan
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
