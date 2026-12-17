#!/usr/bin/env bash
# Run with the solver and engine built from the same checkout throughout.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-runs/paranoid-release-40}"
mkdir -p "$out"
export AGENT_IMAGE=paranoid-ai-worker SERVER_IMAGE=paranoid-ai-engine
export DEFER_GRADING=1 RESUME_MATRIX=1 NATIVE_MTP=1
unset QWEN4_SMOKE_ONLY JUDGE_DIR AGENT_IMPLEMENTATION_BASE_URL AGENT_FEEDBACK_BASE_URL
unset FEEDBACK_MODEL_PROFILE MODEL_SERVER_CONTAINER MODEL_SERVER_PORT REBUILD_AGENT_IMAGE
export SKIP_AGENT_IMAGE_BUILD=1
profiles=(qwen4-swift-quasar qwen4-heretic-v3 gemma4-31b-qat-mtp qwen3.8-27b
          gemma4-26b-qat-xl huihui-qwen3.8-27b-abliterated qwen4-original-quasar)
fingerprint() {
  docker image inspect -f '{{.Id}}' "$AGENT_IMAGE" "$SERVER_IMAGE"
  sha256sum feedback_agent/*.py benchmarks/{tasks,suites}.json scripts/*.sh scripts/*.py Dockerfile docker/llama-cpp* compose.yaml .dockerignore
}
if [[ -e "$out/freeze" ]]; then
  fingerprint | diff "$out/freeze" -
else
  if compgen -G "$out/*/*/results.json" >/dev/null; then
    echo "Cannot adopt measured tasks without their freeze file" >&2
    exit 1
  fi
  fingerprint >"$out/freeze.tmp"
  mv "$out/freeze.tmp" "$out/freeze"
fi
for profile in "${profiles[@]}"; do
  fingerprint | diff "$out/freeze" -
  echo "Starting $profile"
  MODEL_PROFILE="$profile" bash scripts/benchmark_qwen4.sh "$out/$profile"
done
fingerprint | diff "$out/freeze" -
SOLVER_PROFILES="${profiles[*]}" MODEL_PROFILE=qwen4-original JUDGE_DIR="$out" bash scripts/benchmark_qwen4.sh "$out/judge"
fingerprint | diff "$out/freeze" -
