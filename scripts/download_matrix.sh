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
eval "$(python3 -m feedback_agent.model_profiles env muse-glimmer-1.5-30b-qad)"
revision=916bf4e6737f6e99751310a7d4c569f21da516aa
fetch "$MODEL_FILE" ded20b3bb3e98b9872a53e6e4c59b4b2e4c77d793c9559ac5c534d415addeb91
fetch "$MODEL_DRAFT_FILE" f60ab6dee1087d830cea161e8b9aa0190fe4e1dd857a78caa892aa2664f461d2
eval "$(python3 -m feedback_agent.model_profiles env gemma4-e4b-qat-mtp)"
revision=8c5a9e4fd5482e2be20fe0bf013b4c262a8f4265
fetch "$MODEL_FILE" df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3
fetch "$MODEL_DRAFT_FILE" 423074e537504b4f9ec5eafed5c639fac82c96631626efccacdd3c4039b20605
if [[ ${1:-} == --extra-only ]]; then exit 0; fi
eval "$(python3 -m feedback_agent.model_profiles env gemma4-26b-qat-xl)"
revision=7b92b5b28818151e8669af2e45e88d6086f490dd
fetch "$MODEL_FILE" a7c5bc715f5ff8e99a3e8901ce7d2b42b402c669bf24f7c5250747633d0f5891
fetch "$MODEL_DRAFT_FILE" 7272d97595f0d4c74bd7b623492b7dbdaafd8b7c72f329a8270ba4eca68f768a
eval "$(python3 -m feedback_agent.model_profiles env huihui-qwen3.8-27b-abliterated)"
revision=c4b90228246aef7ecc6cb2be9d80575a911a0f3a
fetch "$MODEL_FILE" ebbc66b45cf36bf47dc052d560337ff047a8b4eef851c8919d83d623703b6aa4
bash scripts/download_qwen4.sh qwen4-original-quasar
