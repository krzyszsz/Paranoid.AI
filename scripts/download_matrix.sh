#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
fetch() {
  local file="$1" hash="$2" target="$MODEL_LOCAL_DIR/$1"
  mkdir -p "$(dirname "$target")"
  if [[ ! -f $target ]]; then
    python3 -m paranoid_ai.hub_token "https://huggingface.co/$MODEL_REPO_ID/resolve/$revision/$file" "$target.partial"
    echo "$hash  $target.partial" | sha256sum -c
    mv "$target.partial" "$target"
  else
    echo "$hash  $target" | sha256sum -c
  fi
}
eval "$(python3 -m feedback_agent.model_profiles env gemma4-26b-qat-xl)"
revision=7b92b5b28818151e8669af2e45e88d6086f490dd
fetch "$MODEL_FILE" a7c5bc715f5ff8e99a3e8901ce7d2b42b402c669bf24f7c5250747633d0f5891
fetch "$MODEL_DRAFT_FILE" 7272d97595f0d4c74bd7b623492b7dbdaafd8b7c72f329a8270ba4eca68f768a
eval "$(python3 -m feedback_agent.model_profiles env huihui-qwen3.8-27b-abliterated)"
revision=c4b90228246aef7ecc6cb2be9d80575a911a0f3a
fetch "$MODEL_FILE" ebbc66b45cf36bf47dc052d560337ff047a8b4eef851c8919d83d623703b6aa4
bash scripts/download_qwen4.sh qwen4-original-quasar
