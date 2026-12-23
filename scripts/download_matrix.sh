#!/usr/bin/env bash
# No implicit model downloads during a measured run. Verify every shard,
# draft head and vision adapter before loading the first model.
set -euo pipefail
cd "$(dirname "$0")/.."
manifest=benchmarks/weights.json
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --verify ) ]]; then
  echo "Usage: $0 [--verify]" >&2
  exit 2
fi
python3 -c 'import json,sys
from feedback_agent.model_profiles import PUBLICATION
if list(json.load(sys.stdin)) != list(PUBLICATION):
    raise SystemExit("Unexpected profiles or profile order in the measurement manifest")' < "$manifest"
while read -r profile; do
  metadata=$(python3 -m feedback_agent.model_profiles env "$profile")
  eval "$metadata"
  revision=$(jq -er --arg p "$profile" '.[$p].revision' "$manifest")
  while IFS=$'\t' read -r local_name remote hash; do
    target="$MODEL_LOCAL_DIR/$local_name"
    if [[ ! -f $target && ${1:-} != --verify ]]; then
      mkdir -p "$(dirname "$target")"
      if [[ -f $target.partial.aria2 ]]; then
        echo "Resume this multi-part transfer with aria2 before proceeding: $target" >&2
        exit 1
      fi
      python3 -m paranoid_ai.hub_token "https://huggingface.co/$MODEL_REPO_ID/resolve/$revision/$remote" "$target.partial" </dev/null
      if ! echo "$hash  $target.partial" | sha256sum -c; then
        mv -n "$target.partial" "$target.failed-$(date +%s)"
        echo "Checksum failed. Quarantined partial file; retry the download." >&2
        exit 1
      fi
      mv "$target.partial" "$target"
    else
      echo "$hash  $target" | sha256sum -c
    fi
  done < <(jq -r --arg p "$profile" '.[$p].files | to_entries[] | [.key,.value.remote,.value.sha256] | @tsv' "$manifest")
done < <(jq -r 'keys_unsorted[]' "$manifest")
