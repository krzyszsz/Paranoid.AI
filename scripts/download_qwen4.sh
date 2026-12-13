#!/usr/bin/env bash
# Fetch the exact two GGUF shards used by the Qwen4 benchmark launcher.
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
  qwen4-heretic-v3)
    revision=a31d2884817f3a887bf3df014d9ac4106a287b18
    hash=527d0266c8b935641a1b0980345493968fd27f6e965b02260b4616108912f702 ;;
  qwen4-swift)
    revision=6e756eda6afacf513878395e435ba72364288f1d
    hash=0b027aaa6adf3c015488d9199819711db9c1d7cc72dd400d848fcf10c11ac6d6 ;;
  qwen4-original)
    revision=3260a77d6f04ad2a5b227b1915b6a1d148140fad
    hash=df7f699db92f4950ec820c89925eb40d912ea6a4c3f0388610b37ffe8a9421e6 ;;
  *) echo "Usage: $0 qwen4-heretic-v3|qwen4-swift|qwen4-original" >&2; exit 2 ;;
esac
profile=$(python3 -m feedback_agent.model_profiles env "$1")
eval "$profile"
mkdir -p "$MODEL_LOCAL_DIR"
url="https://huggingface.co/$MODEL_REPO_ID/resolve/$revision"
if [[ $1 == qwen4-original ]]; then url="$url/UD-Q4_K_XL"; fi
fetch() {
  local file="$1" expected="$2" target="$MODEL_LOCAL_DIR/$1"
  if [[ ! -f "$target" ]]; then
    curl -fsSL --retry 5 -C - -o "$target.partial" "$url/$file"
    echo "$expected  $target.partial" | sha256sum --check
    mv "$target.partial" "$target"
  else
    echo "$expected  $target" | sha256sum --check
  fi
}
fetch "$MODEL_FILE" "$hash"
fetch "${MODEL_FILE/00001-of/00002-of}" 419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4
