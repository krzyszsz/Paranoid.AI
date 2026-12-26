#!/usr/bin/env bash
# Measure only. Never use a participant to judge its own submissions.
set -euo pipefail
cd "$(dirname "$0")/.."
export AGENT_IMAGE=paranoid-ai-worker SERVER_IMAGE=paranoid-ai-engine
export PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1
export RESUME_MATRIX=1
unset QWEN4_SMOKE_ONLY JUDGE_DIR AGENT_IMPLEMENTATION_BASE_URL AGENT_FEEDBACK_BASE_URL
unset FEEDBACK_MODEL_PROFILE MODEL_SERVER_CONTAINER MODEL_SERVER_PORT REBUILD_AGENT_IMAGE
export SKIP_AGENT_IMAGE_BUILD=1
out="${1:-runs/publication-50}"
if [[ "$out" == --* ]]; then
  echo 'Usage: publication.sh [new or matching results directory]' >&2
  exit 2
fi
mkdir -p "$out"
exec 7>"$out/.matrix.lock"
flock -n 7 || exit 2
freeze="$out/freeze"
fingerprint() {
  docker image inspect -f '{{.Id}}' "$AGENT_IMAGE" "$SERVER_IMAGE"
  sha256sum feedback_agent/*.py feedback_agent/skills.json paranoid_ai/*.py benchmarks/*.{py,json,md,png} scripts/*.sh scripts/*.py Dockerfile docker/llama-cpp* compose.yaml .dockerignore | LC_ALL=C sort
}
npm ci --prefix benchmarks --ignore-scripts --no-audit --no-fund
BENCHMARK_PRIVATE_NETWORK=agentic-q4-egress python3 -m scripts.benchmark_preflight
bash scripts/download_matrix.sh --verify
if [[ ! -e "$freeze" ]]; then
  if compgen -G "$out/*/*/results.json" >/dev/null; then
    echo "Cannot adopt measured tasks without their freeze file" >&2
    exit 1
  fi
  fingerprint >"$freeze.tmp"
  mv "$freeze.tmp" "$freeze"
fi
for profile in $(jq -r 'keys_unsorted[]' benchmarks/weights.json); do
  # Never spend text-task memory on a projector. Use a new, exclusive
  # model process for the image task, after the text server has exited.
  for part in text vision; do
    fingerprint | diff "$freeze" -
    echo "Starting $profile ($part)"
    MODEL_PROFILE="$profile" BENCHMARK_PART="$part" bash scripts/benchmark_qwen4.sh "$out/$profile"
  done
done
fingerprint | diff "$freeze" -
python3 -m scripts.review_results "$out"
