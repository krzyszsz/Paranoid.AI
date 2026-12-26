# Verification and measurement

Use this guide for development, not installation. The [quick start](../README.md)
does not require a Python or JavaScript environment on the host.

## Tests

Use a clean Linux checkout with Docker Compose, Node 26 and npm.

```bash
npm --prefix benchmarks ci --ignore-scripts
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
docker compose build
mkdir -p runs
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

- [Session tests](../tests/test_sessions.py) exercise controller restarts,
  simultaneous CLI submissions, interrupted edits, missing model recovery
  and the same session in two browser tabs.
- [Playwright tests](../tests/test_web_ui.py) use the real HTTP controller and
  temporary storage, with inference and Hugging Face responses simulated.
  The two-tab scenario closes a live WebSocket, checks the replacement
  connection, reloads during a run, stops from the mobile settings drawer and
  continues in a new task with the prior turns. Additional cases switch presets
  during loading, pause and resume from another tab, stage settings for the
  next task and verify blank limits on short screens.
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
- [Retry-limit tests](../tests/test_retry_limits.py) exercise finite and unlimited
  policies with scripted decisions, including partial limits and explicit blockers.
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

## Memory checks

The presets are starting points, not guarantees for every driver. On a
Radeon 8060S with shared memory, each local check loaded **one** model in
Docker, submitted a short arithmetic prompt, checked the answer and compared
the formatted token count with server usage. These are **not benchmark scores**.

The table shows the increase in the driver's VRAM plus GTT counters after
the request, not peak process RSS. For shared-memory profiles we also allow
for the configured CPU prompt cache. Hybrid rows target **GPU only**, with
32 GiB of additional host RAM. Qwen4's on-demand embedding rows depend on
the SSD and OS page cache. The 24 GiB profile cannot keep the entire model
resident. The local tests do not establish throughput or capacity on CUDA.

| Preset | Budget | Text window | Output ceiling | GPU delta (MiB) | Prompt cache (MiB) |
|---|---:|---:|---:|---:|---:|
| Gemma 4 E4B | 8 GiB | 131,072 | 65,536 | 5,783 | 256 |
| Qwen4 IQ4_XS | 8 GiB GPU | 114,688 | 65,536 | 6,685 | 512 |
| Qwen4 IQ4_XS | 12 GiB GPU | 131,072 | 65,536 | 10,263 | 512 |
| Qwen4 IQ4_XS | 16 GiB GPU | 131,072 | 65,536 | 13,612 | 512 |
| Gemma 4 12B QAT | 16 GiB | 262,144 | 131,072 | 10,054 | 512 |
| Swift Q3 | 24 GiB | 98,304 | 65,536 | 20,015 | 256 |
| Gemma 4 31B QAT | 40 GiB | 262,144 | 131,072 | 29,913 | 1,024 |
| Muse Glimmer 1.5 | 40 GiB | 1,048,576 | 131,072 | 25,446 | 1,024 |
| Qwen3.8 27B | 40 GiB | 262,144 | 131,072 | 27,912 | 1,024 |
| Swift Q4 | 48 GiB | 262,144 | 131,072 | 28,311 | 1,024 |
| Original Q4 | 48 GiB | 262,144 | 131,072 | 28,182 | 1,024 |
| Heretic v3 Q4 | 48 GiB | 262,144 | 131,072 | 28,328 | 1,024 |
| Mistral 5 Nano Preview Q2 | 48 GiB | 524,288 | 131,072 | 40,455 | 256 |

Sizing targets at most **85% of the budget** on the measured path.
These checks used Q8_0 for both K and V, Flash Attention and a single
server slot. The allocation already includes KV and draft buffers. Don't
extrapolate it to an FP16 cache or another architecture. A full Qwen4 Q4
profile also allows about 11 GiB for lazy embeddings and 1 GiB for working
space. Larger trial contexts reduced that margin. With a 2,048-token
microbatch, Original and Heretic used 29,601 and 29,595 MiB respectively;
the 512-token setting in the table leaves more room for the embeddings.

E4B and Nano use a measured 65,536-token window for image jobs. For the Qwen4
adapters we budget 196,608 tokens at 48 GiB and 49,152 at 24 GiB, based
on adapter sizes and measured cache growth rather than full vision runs.
Leave additional headroom for other applications and reduce context if needed.

The output limit includes reasoning. Generation stops earlier on a normal
answer. Implementation and zero-shot calls normally allow half the context,
with a 65,536-token allowance from 98,304 tokens up and a ceiling of 131,072.
Routine reviews allow 2,048 tokens beyond thinking for the decision JSON.
The final review also returns the user-facing answer, so it adds 32,768
tokens for windows up to 131,072 or 49,152 for larger windows. Retries
that regenerate an answer or complete files include the same extra room.
All calls respect the model's output ceiling and the space left after input.
Managed requests measure the rendered input before generation, reduce
output and thinking limits together, and never use silent context shift.
History compaction preserves the first request and recent evidence.
An oversized protected input is an error, not an instruction to drop it.

### Engine and sampling

The [Vulkan build](../docker/llama-cpp-vulkan.Dockerfile) pins
[llama.cpp 77fe485](https://github.com/ggml-org/llama.cpp/commit/77fe485d30d9686f0908eca1da1b90b94673a3c7);
the [NVIDIA override](../compose.nvidia.yaml) pins the CUDA image by digest.
The [catalogue](../paranoid_ai/catalog.py) is shared by the UI and measurement
profiles. [Qwen4](https://huggingface.co/Qwen/Qwen4-35B-A3B) and
[Qwen3.8](https://huggingface.co/Qwen/Qwen3.8-27B) use thinking sampling
(temperature 1, top-p 0.95, top-k 20). [Gemma](https://huggingface.co/google/gemma-4-31B-it)
and [Glimmer](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-GGUF)
use top-k 64. Glimmer uses DFlash-2 instead of MTP. Sampling follows the
model families; local reasoning allowances are engineering choices, not
claims of an optimum. Both modes request 8,192 thinking tokens. Critical
Harness turns can use 16,384. Qwen4, Qwen3.8 and Glimmer use `xhigh`;
Gemma uses its on/off switch with thinking on.

[Gemma 4 12B QAT](https://huggingface.co/unsloth/gemma-4-12B-it-qat-GGUF)
uses the UD-Q4_K_XL weights and the [Q4_0 MTP drafter](https://huggingface.co/unsloth/gemma-4-12B-it-qat-GGUF/blob/main/MTP/README.md)
with up to four draft tokens.
Both text and screenshot checks used the full 262,144-token window under a
16 GiB Docker limit. The largest observed GPU delta was 10,054 MiB for text
and 10,556 MiB for vision. The server also counted a 200,016-token input;
only the short prompts were used for generation.

[Mistral 5 Nano](https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview)
uses high effort, temperature 1, top-p 1 and min-p 0.005, without top-k
filtering. The [UD-Q2_K_XL weights](https://unsloth.ai/docs/models/mistral-5-nemochonk)
trade precision for capacity. The preset uses neither Qwen4's lazy embedding
mode nor the extra MTP weights. At 524,288 tokens the short text check
answered correctly at 20.1 decode tokens/s. With the F16 adapter, a separate
check correctly read both masses, force directions and the slope from a diagram
at 33.2 decode tokens/s. The GPU delta was 41,051 MiB before the prompt cache.
These probes check model loading, not sustained speed or reasoning quality.

## Next measurement

No historical scores carry forward. The [manifest](../benchmarks/weights.json)
has nine models: E4B, Gemma 12B, Gemma 31B, Glimmer, Swift, Original, Heretic,
Qwen3.8 and Mistral 5 Nano. Each gets both modes on [50 tasks](../benchmarks/suites.json).
There are **900 submissions**, including 180 that may require independent
review. See the [scoring protocol](../benchmarks/REVIEW.md) before running.

1. On the Linux Vulkan measurement host, build the images and run the tests
   above. Install Python 3.11+, npm, curl, jq and flock. Use
   `bash scripts/download_matrix.sh` to prepare the pinned revisions under
   `~/models`, separate from the app library. Mismatched existing files are
   not overwritten. Verify with `bash scripts/download_matrix.sh --verify`.
2. With the GPU free, run `bash scripts/publication.sh`. Before loading a model,
   the launcher installs the pinned benchmark dependencies, prepares every task
   in temporary storage, checks the Docker worker's tools and browser, and
   verifies the weight hashes. A failed preflight is not a submission.
   The launcher checks the code and image freeze
   between runs, runs text and vision separately,
   and unloads each server before starting the next. Both modes get the
   same inference preset. Each submission gets **90 minutes** in total,
   excluding model loading and grading. Harness gets the initial attempt
   and up to **three retries** per phase, implementation step and whole
   approach, all sharing that clock. A deadline ends the submission with
   zero credit. These limits do not change the WebUI. For an interruption,
   rerun the same command on the same checkout and images. Completed failures
   are retained. A changed freeze requires a new output directory. For unattended
   runs, connect the runner service's `OnFailure=` to a local notification unit
   so crashes are reported without waiting for a scheduled progress check.
3. Inspect `runs/publication-50/`. Each raw row includes wall time, delivery
   status, validation evidence, processed and cached input, generated tokens,
   generation time, decode and end-to-end tokens/s, and draft counts when
   available. Rates exclude model loading and post-run grading. Decode speed
   divides total output by generation time across calls, not the mean of
   individual speeds. Zero-shot logs include the bounded model response
   even on delivery errors; the row records the finish reason and usage.
   Keep raw artifacts until independent review finishes.
