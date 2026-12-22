#!/usr/bin/env bash
set -euo pipefail
export NANO_MODE=data
exec "$(dirname "$0")/run_retag.sh" "$@"
