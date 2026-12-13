#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [ -z "${MODEL_PROFILE:-}" ]; then
  echo "Set MODEL_PROFILE to one local model profile before running benchmarks." >&2
  exit 2
fi
MODEL_PROFILE="$(PYTHONPATH="$REPO_ROOT" python3 - "$MODEL_PROFILE" <<'PY'
import sys
from feedback_agent.model_profiles import resolve_profile

print(resolve_profile(sys.argv[1]).name)
PY
)"

ARGS=("$@")
IMPLEMENTATION_PROFILE=""
HAS_IMPLEMENTATION_PROFILE=0
for ((index = 0; index < ${#ARGS[@]}; index++)); do
  argument="${ARGS[index]}"
  case "$argument" in
    --implementation-profile)
      IMPLEMENTATION_PROFILE="${ARGS[index + 1]:-}"
      if [ -z "$IMPLEMENTATION_PROFILE" ]; then
        echo "--implementation-profile requires a value." >&2
        exit 2
      fi
      HAS_IMPLEMENTATION_PROFILE=1
      ;;
    --implementation-profile=*)
      IMPLEMENTATION_PROFILE="${argument#*=}"
      HAS_IMPLEMENTATION_PROFILE=1
      ;;
  esac
done

if [ "$HAS_IMPLEMENTATION_PROFILE" = "1" ]; then
  IMPLEMENTATION_PROFILE="$(PYTHONPATH="$REPO_ROOT" python3 - "$IMPLEMENTATION_PROFILE" <<'PY'
import sys
from feedback_agent.model_profiles import resolve_profile

print(resolve_profile(sys.argv[1]).name)
PY
)"
  if [ "$IMPLEMENTATION_PROFILE" != "$MODEL_PROFILE" ]; then
    echo "MODEL_PROFILE and --implementation-profile must identify the same server." >&2
    exit 2
  fi
else
  ARGS+=(--implementation-profile "$MODEL_PROFILE")
fi

for profile_flag in --feedback-profile --manual-grader-profile; do
  value=""
  for ((index = 0; index < ${#ARGS[@]}; index++)); do
    argument="${ARGS[index]}"
    case "$argument" in
      "$profile_flag")
        value="${ARGS[index + 1]:-}"
        if [ -z "$value" ]; then
          echo "$profile_flag requires a value." >&2
          exit 2
        fi
        ;;
      "$profile_flag"=*)
        value="${argument#*=}"
        ;;
    esac
  done
  if [ -n "$value" ]; then
    value="$(PYTHONPATH="$REPO_ROOT" python3 - "$value" <<'PY'
import sys
from feedback_agent.model_profiles import resolve_profile

print(resolve_profile(sys.argv[1]).name)
PY
)"
    if [ "$value" != "$MODEL_PROFILE" ]; then
      echo "This machine is configured for one loaded model. $profile_flag must match $MODEL_PROFILE." >&2
      exit 2
    fi
  fi
done

SERVER_CONTAINER="$(PYTHONPATH="$REPO_ROOT" python3 - "$MODEL_PROFILE" <<'PY'
import sys
from feedback_agent.model_profiles import resolve_profile

print(resolve_profile(sys.argv[1]).container_name)
PY
)"

if ! command -v flock >/dev/null 2>&1; then
  echo "flock is required to serialize benchmark runs." >&2
  exit 1
fi
BENCHMARK_LOCK="$(PYTHONPATH="$REPO_ROOT" python3 - <<'PY'
from feedback_agent.benchmark_lock import benchmark_lock_path

print(benchmark_lock_path())
PY
)"
exec 8>"$BENCHMARK_LOCK"
if ! flock -n 8; then
  echo "Another benchmark or model-evaluation run is already active." >&2
  exit 2
fi

if docker info >/dev/null 2>&1; then
  DOCKER=(docker)
else
  DOCKER=(sudo docker)
fi

SERVER_STARTED=0
cleanup_server() {
  status=$?
  trap - EXIT INT TERM
  if [ "$SERVER_STARTED" = "1" ]; then
    "${DOCKER[@]}" rm -f "$SERVER_CONTAINER" >/dev/null 2>&1 || true
  fi
  exit "$status"
}
trap cleanup_server EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

MODEL_PROFILE="$MODEL_PROFILE" bash "$SCRIPT_DIR/start_default_model_server.sh"
SERVER_STARTED=1
cd "$REPO_ROOT"
AGENTIC_BENCHMARK_LOCK_FD=8 python3 scripts/run_benchmarks.py "${ARGS[@]}"
