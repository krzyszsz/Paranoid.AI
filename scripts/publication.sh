#!/usr/bin/env bash
# Run with the solver and engine built from the same checkout throughout.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-runs/paranoai-40}"
mkdir -p "$out"
export AGENT_IMAGE=paranoai-worker SERVER_IMAGE=paranoai-engine
export DEFER_GRADING=1 RESUME_MATRIX=1 NATIVE_MTP=1
profiles=(qwen4-swift-quasar qwen4-heretic-v3 gemma4-31b-qat-mtp qwen3.8-27b
          gemma4-26b-qat-xl huihui-qwen3.8-27b-abliterated qwen4-original-quasar)
fingerprint() {
  docker image inspect -f '{{.Id}}' "$AGENT_IMAGE" "$SERVER_IMAGE"
  sha256sum feedback_agent/*.py benchmarks/{tasks,suites}.json scripts/{publication,benchmark_qwen4}.sh scripts/{run_benchmarks,judge_matrix}.py
}
if [[ -e "$out/freeze" ]]; then
  fingerprint | diff "$out/freeze" -
else
  fingerprint >"$out/freeze"
fi
for profile in "${profiles[@]}"; do
  fingerprint | diff "$out/freeze" -
  echo "Starting $profile"
  MODEL_PROFILE="$profile" bash scripts/benchmark_qwen4.sh "$out/$profile"
done
fingerprint | diff "$out/freeze" -
MODEL_PROFILE=qwen4-original JUDGE_DIR="$out" bash scripts/benchmark_qwen4.sh "$out/judge"
