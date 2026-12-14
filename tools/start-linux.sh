#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# No default root: without --root the agent uses the system root
# (whole PC), as on Windows. Pass an explicit --root to limit the
# base for relative paths.
exec python3 src/agent.py --runtime-dir "$PWD/runtime" "$@"
