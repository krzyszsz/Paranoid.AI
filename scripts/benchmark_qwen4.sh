#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export MODEL_PROFILE="${MODEL_PROFILE:-qwen4-swift-quasar}"
case "$MODEL_PROFILE" in
  qwen4-heretic-v3|qwen4-original|qwen4-swift-quasar|qwen4-original-quasar) ;;
  gemma4-26b-qat-xl|gemma4-31b-qat-mtp|qwen3.8-27b|huihui-qwen3.8-27b-abliterated) ;;
  muse-glimmer-1.5-30b-qad|gemma4-e4b-qat-mtp|mistral5-nano) ;;
  *) echo "Unsupported suite profile" >&2; exit 2 ;;
esac
export AGENT_IMAGE="${AGENT_IMAGE:-paranoid-ai-worker}"
export BENCHMARK_PRIVATE_NETWORK=agentic-q4-egress
export DOCKER_NETWORK="$BENCHMARK_PRIVATE_NETWORK"
eval "$(python3 -m feedback_agent.model_profiles env "$MODEL_PROFILE")"
image="${SERVER_IMAGE:-paranoid-ai-engine}"
cache_mib=$PROFILE_CACHE_MIB
ubatch=$PROFILE_UBATCH
spec_args=""
engine_args="--metrics --temp $PROFILE_TEMP --top-p $PROFILE_TOP_P --top-k $PROFILE_TOP_K --min-p $PROFILE_MIN_P $PROFILE_LLAMA_EXTRA_ARGS"
suite=publication-text
if [[ ${BENCHMARK_PART:-text} == vision ]]; then
  test -s "$MMPROJ_PATH"
  suite=publication-vision
  engine_args+=" --mmproj /model/$MMPROJ_FILE"
fi
if [[ -n $MODEL_DRAFT_FILE ]]; then
  test -s "$MODEL_DRAFT_PATH"
  engine_args+=" --model-draft /model/$MODEL_DRAFT_FILE"
fi
if [[ -n $SPEC_TYPE ]]; then
  spec_args="--spec-type $SPEC_TYPE --spec-draft-n-max $SPEC_DRAFT_N_MAX"
fi
output="${1:-runs/$MODEL_PROFILE}"
mkdir -p "$output"
exec 8>"$(python3 -c 'from feedback_agent.benchmark_lock import benchmark_lock_path; print(benchmark_lock_path())')"
flock -n 8 || exit 2
export AGENTIC_BENCHMARK_LOCK_FD=8
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/agentic-feedback-model-server-${UID}.lock"
flock -n 9 || exit 2
python3 -m feedback_agent.model_server_guard check-exclusive
docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1 || docker network create "$DOCKER_NETWORK"
docker network inspect "$DOCKER_NETWORK" | jq -e '
  .[0] | (.Internal | not) and .Driver == "bridge" and (.Containers | length == 0)' >/dev/null
docker image inspect "$AGENT_IMAGE" >/dev/null
test -s "$MODEL_PATH"
test -s "${MODEL_PATH/00001-of/00002-of}"
# Atomically claim the same Docker name as interactive and host sessions.
server=$(docker run --name paranoid-ai-inference --network-alias "$CONTAINER" -d --network "$DOCKER_NETWORK" \
  --label agentic-feedback.model-server=1 --label "agentic-feedback.model-profile=$MODEL_PROFILE" \
  --memory="$MEM_LIMIT" --memory-swap="$MEM_LIMIT" --pids-limit=512 \
  --user="$(id -u):$(id -g)" --cap-drop=ALL --security-opt=no-new-privileges --security-opt label=disable \
  --device=/dev/dri/renderD128 --read-only --tmpfs /tmp:size=512m -e HOME=/tmp \
  -v "$MODEL_LOCAL_DIR:/model:ro" -e MODEL="/model/$MODEL_FILE" -e PORT="$PORT" \
  -e CTX_SIZE="$CTX_SIZE" -e CACHE_RAM_MIB="$cache_mib" -e UBATCH_SIZE="$ubatch" \
  -e "EXTRA_ARGS=--device Vulkan0 --jinja --no-agent --no-ui --no-context-shift --reasoning on --reasoning-format deepseek $engine_args $spec_args" "$image")
cleanup() {
  docker logs "$server" >"$output/server-$(date +%s).log" 2>&1 || true
  docker rm -f "$server" >/dev/null
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for attempt in {1..150}; do
  if docker exec "$server" curl -fs "http://127.0.0.1:$PORT/health"; then
    break
  fi
  if [[ $(docker inspect -f '{{.State.Running}}' "$server") != true || $attempt == 150 ]]; then
    docker logs --tail 40 "$server"
    exit 1
  fi
  sleep 2
done
docker stats --no-stream "$server"
if [[ ${QWEN4_SMOKE_ONLY:-0} == 1 ]]; then
  docker run --rm --network "$DOCKER_NETWORK" --entrypoint curl "$AGENT_IMAGE" \
    -fsS "http://$CONTAINER:$PORT/v1/chat/completions" -H 'Content-Type: application/json' \
    -d '{"messages":[{"role":"user","content":"What is 12 plus 8? Reply with the integer."}],"max_tokens":512}'
  exit
fi
export BENCHMARK_METRICS_CONTAINER="$server"
for mode in single-shot harness; do
  selection=()
  if [[ ${RESUME_MATRIX:-0} == 1 ]]; then selection+=(--retain-completed); fi
  python3 -u scripts/run_benchmarks.py --implementation-profile "$MODEL_PROFILE" \
    --suite "$suite" "${selection[@]}" --mode "$mode" --docker-isolation --no-rebuild-agent-image \
    --output-dir "$output/$mode"
done
