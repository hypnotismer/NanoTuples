#!/usr/bin/env bash
set -euo pipefail
export NANO_MODE=mc
exec "$(dirname "$0")/run_retag.sh" "$@"
