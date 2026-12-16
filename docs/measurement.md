# Measuring Paranoid.AI

The chat UI and the benchmark have different Direct output contracts. The
benchmark requests a file bundle in one shot. The UI displays a chat answer.
The Harness runs the same workflow in both.

## Calibration notes

The previous Swift QUASAR series was interrupted. Its partial grades are not a
new baseline. Two reviewed failures were marked resolved by the solver:

- Interval merge: the analysis considered competing definitions of touching
  intervals. The model tested adjacent integers as contiguous; the independent
  grader required overlap. Clarify the corpus in a new version, not the solver.
- Shell fanout: the validator could not read an expected output. Passing the
  model's own checks did not establish compatibility with the external caller.
  Keep external validation separate from the model's completion claims.

In an independent file-writing smoke test, the model planned an incorrect
byte count. Its reviewer detected the error, corrected the requirements and
preserved the correct artifact. Compaction occurred during that run. These
examples do not establish a recurring prompt defect or justify new heuristics.
No solver prompts or grading fixtures were changed.

## Fixed-judge series

Build with Compose. Reserve the GPU for this series and install the weights
listed in scripts/publication.sh. scripts/download_matrix.sh fetches the three
additional targets for the local test host, not every prerequisite. The
existing Qwen4 download script covers the other Qwen4 variants.

Run `bash scripts/publication.sh` on Linux with Docker, Python, jq and flock.
Each solver runs 40 zero-shot and 40 harness tasks. The two Qwen3.8 models
and Heretic v3 use UD-Q4_K_XL, not verified QAT. Both Gemmas and the two
QUASAR models use QAT releases. All seven request MTP.

The 34 executable checks are performed immediately. Six open-ended tasks
per mode are deferred unless submission failed. After the final solver
unloads, a fixed Qwen4 Original UD-Q4_K_XL judge receives the task, rubric,
bounded workspace and validation evidence without an explicit solver label.
Artifacts can still disclose identity, and the judge shares a family with
several solvers. Review disputed or missing evidence before publication.

Run the same command again after interruption. The freeze file checks source
and image identity. Completed results, including failures, are retained.
Raw results are not overwritten by judging. Inspect judged.json and grades.md
under runs/paranoai-40. Do not combine self-judged historical scores with this
series.

## Tests

After building, run from a Linux checkout:

```bash
docker run --rm --init --entrypoint env -v "$PWD:/src:ro" -w /src paranoai-worker -u AGENT_IN_CONTAINER python -m pytest -p no:cacheprovider -q tests
```

On SELinux hosts use a suitable shared container label for the test checkout.
Use a clean checkout without local secrets or downloaded models.
