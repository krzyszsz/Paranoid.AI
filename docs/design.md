# Paranoid.AI design

Goal: start with one Compose command, choose a model and work in one project.
A normal user never needs to edit a JSON configuration or install Python.

## Boundaries

- A trusted localhost controller owns the API, UI, downloads, projects and history.
  It uses the Docker daemon to create sibling containers, not privileged nested Docker.
  A Docker socket is effectively host administration. Only run a trusted controller
  image. Require a random session key and never send it to workers.
- A single inference container sees read-only model files and the GPU. Keep a
  private internal network for inference. An OpenAI-compatible adapter can use
  an independently managed engine instead.
- A disposable worker sees one project or a temporary workspace, never the full
  data directory. It joins an outbound network only when requested. Internet
  access can leak project contents; offline mode is a network boundary, not a prompt.
- Do not expose a general-purpose host shell over HTTP. Host actions need an
  independent human approval boundary. No automatic privilege escalation.
- Keep data under one host directory: models, projects, session logs, preferences
  and private credentials. Keep benchmarks and answer keys outside worker images.

## Execution

Serialize downloads and inference. Validate options before spawning processes.
Direct makes one generation request. Harness uses the same CLI workflow as the
benchmark. Log events as text, never HTML; imported transcripts are data only.
Model choices are independent of engine configuration. Switching weights unloads
the previous server first. Memory recommendations are estimates, not guarantees.

## Measurement

Keep old scores explicitly historical. Diagnose recurring failures from raw evidence,
then calibrate on independent tasks. Freeze before measuring. Run the same 40
inputs in both modes per model. Separate model judging from solving; use a fixed
grader, blinded submissions and independent review of unclear results. Keep new
scores separate from the previous self-graded series.
