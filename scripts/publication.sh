#!/usr/bin/env bash
# Run with the solver and engine built from the same checkout throughout.
set -euo pipefail
cd "$(dirname "$0")/.."
export AGENT_IMAGE=paranoid-ai-worker SERVER_IMAGE=paranoid-ai-engine
export PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1
export DEFER_GRADING=1 RESUME_MATRIX=1 NATIVE_MTP=1
unset QWEN4_SMOKE_ONLY JUDGE_DIR AGENT_IMPLEMENTATION_BASE_URL AGENT_FEEDBACK_BASE_URL
unset FEEDBACK_MODEL_PROFILE MODEL_SERVER_CONTAINER MODEL_SERVER_PORT REBUILD_AGENT_IMAGE
export SKIP_AGENT_IMAGE_BUILD=1
profiles=(qwen4-swift-quasar qwen4-heretic-v3 gemma4-31b-qat-mtp qwen3.8-27b
          gemma4-26b-qat-xl huihui-qwen3.8-27b-abliterated qwen4-original-quasar
          muse-glimmer-1.5-30b-qad gemma4-e4b-qat-mtp)
fingerprint() {
  docker image inspect -f '{{.Id}}' "$AGENT_IMAGE" "$SERVER_IMAGE"
  sha256sum feedback_agent/*.py benchmarks/{tasks,suites}.json scripts/*.sh scripts/*.py Dockerfile docker/llama-cpp* compose.yaml .dockerignore | LC_ALL=C sort
}
check_original() {
  # The first two lines identify the worker and engine, in order. The glob
  # order of the remaining entries depends on the launcher's locale.
  fingerprint | diff <(head -n 2 "$out/freeze"; tail -n +3 "$out/freeze" | LC_ALL=C sort) -
}
if [[ ${1:-} == --extend || ${1:-} == --check-extension ]]; then
  # Continue the pre-rename release without changing its checkout, images or
  # original freeze. Only the launcher and two additional profiles may differ.
  source_dir=$PWD
  frozen=$(realpath "${2:?Specify the frozen checkout}")
  out="$frozen/runs/paranoid-release-40"
  freeze="$out/freeze.extended"
  export AGENT_IMAGE=paranoai-worker SERVER_IMAGE=paranoai-engine
  cd "$frozen"
  check_original
  stage=$(mktemp -d "$out/.launcher-XXXXXXXX")
  trap 'rm -rf -- "$stage"' EXIT
  git archive b092a7a2ee4fbb89387f1aaba5ffdbfeb031f8e7 feedback_agent benchmarks scripts \
    Dockerfile docker compose.yaml .dockerignore | tar -x -C "$stage"
  cd "$stage"
  check_original
  python3 -m feedback_agent.model_profiles list | jq -S . >original.json
  cp "$source_dir/feedback_agent/model_profiles.py" feedback_agent/
  cp "$source_dir/scripts/"{benchmark_qwen4,publication}.sh scripts/
  python3 -m feedback_agent.model_profiles list |
    jq -S 'del(.["muse-glimmer-1.5-30b-qad"], .["gemma4-e4b-qat-mtp"])' |
    diff original.json -
  ln -s "$frozen/workspaces" workspaces
  fingerprint >extension.sha256
  if [[ -e "$freeze" ]]; then
    diff "$freeze" extension.sha256
  elif compgen -G "$out/gemma4-e4b-qat-mtp/*/results.json" >/dev/null ||
       compgen -G "$out/muse-glimmer-1.5-30b-qad/*/results.json" >/dev/null; then
    echo "Refusing to adopt extra model results without their freeze" >&2
    exit 1
  fi
  if [[ -e "$out/launcher" ]]; then
    [[ $(realpath "$out/launcher/workspaces") == "$(realpath "$frozen/workspaces")" ]]
    (cd "$out/launcher" && fingerprint) | diff extension.sha256 -
  fi
  if [[ $1 == --check-extension ]]; then
    echo "Verified frozen sources, images and original profiles; no inference started."
    exit 0
  fi
  if [[ ! -e "$freeze" ]]; then
    cp extension.sha256 "$freeze.tmp"
    mv "$freeze.tmp" "$freeze"
  fi
  if [[ ! -e "$out/launcher" ]]; then
    mv -T "$stage" "$out/launcher"
  fi
  cd "$out/launcher"
else
  if [[ ${1:-} == --* ]]; then
    echo "Usage: publication.sh [output | --extend CHECKOUT | --check-extension CHECKOUT]" >&2
    exit 2
  fi
  out="${1:-runs/paranoid-release-40}"
  mkdir -p "$out"
  freeze="$out/freeze"
  if [[ ! -e "$freeze" ]]; then
    if compgen -G "$out/*/*/results.json" >/dev/null; then
      echo "Cannot adopt measured tasks without their freeze file" >&2
      exit 1
    fi
    fingerprint >"$freeze.tmp"
    mv "$freeze.tmp" "$freeze"
  fi
fi
for profile in "${profiles[@]}"; do
  fingerprint | diff "$freeze" -
  echo "Starting $profile"
  MODEL_PROFILE="$profile" bash scripts/benchmark_qwen4.sh "$out/$profile"
done
fingerprint | diff "$freeze" -
SOLVER_PROFILES="${profiles[*]}" MODEL_PROFILE=qwen4-original JUDGE_DIR="$out" bash scripts/benchmark_qwen4.sh "$out/judge"
fingerprint | diff "$freeze" -
