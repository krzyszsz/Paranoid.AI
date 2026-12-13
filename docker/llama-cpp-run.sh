#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -gt 0 ]; then
  exec /usr/local/bin/llama-server "$@"
fi

MODEL="${MODEL:-}"
if [ -z "$MODEL" ]; then
  echo "MODEL is not set. Provide MODEL=/path/to/model.gguf" >&2
  exit 1
fi
if [ ! -f "$MODEL" ]; then
  echo "MODEL file not found: $MODEL" >&2
  exit 1
fi

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8161}"
CTX_SIZE="${CTX_SIZE:-76800}"
GPU_LAYERS="${GPU_LAYERS:-999}"
THREADS="${THREADS:-8}"
PARALLEL="${PARALLEL:-1}"
BATCH_SIZE="${BATCH_SIZE:-2048}"
UBATCH_SIZE="${UBATCH_SIZE:-512}"
FLASH_ATTN="${FLASH_ATTN:-on}"
CACHE_RAM_MIB="${CACHE_RAM_MIB:-8192}"
CACHE_PROMPT="${CACHE_PROMPT:-1}"
CACHE_IDLE_SLOTS="${CACHE_IDLE_SLOTS:-1}"
EXTRA_ARGS="${EXTRA_ARGS:-}"

EXTRA_ARR=()
if [ -n "$EXTRA_ARGS" ]; then
  # shellcheck disable=SC2206
  EXTRA_ARR=($EXTRA_ARGS)
fi

CACHE_ARGS=(--cache-ram "$CACHE_RAM_MIB")
if [ "$CACHE_PROMPT" = "1" ]; then
  CACHE_ARGS+=(--cache-prompt)
else
  CACHE_ARGS+=(--no-cache-prompt)
fi
if [ "$CACHE_IDLE_SLOTS" = "1" ]; then
  CACHE_ARGS+=(--cache-idle-slots)
else
  CACHE_ARGS+=(--no-cache-idle-slots)
fi

exec /usr/local/bin/llama-server \
  --host "$HOST" \
  --port "$PORT" \
  --model "$MODEL" \
  --ctx-size "$CTX_SIZE" \
  --n-gpu-layers "$GPU_LAYERS" \
  --threads "$THREADS" \
  --parallel "$PARALLEL" \
  --batch-size "$BATCH_SIZE" \
  --ubatch-size "$UBATCH_SIZE" \
  --flash-attn "$FLASH_ATTN" \
  "${CACHE_ARGS[@]}" \
  "${EXTRA_ARR[@]}"
