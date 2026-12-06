#!/usr/bin/env bash
# Start OpenAmika in this terminal. Ctrl+C stops the stack.
set -euo pipefail

root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "$root"
if [[ ! -f settings.json ]]; then
    printf '%s\n' 'settings.json is missing. Run ./scripts/setup_linux.sh first.' >&2
    exit 1
fi
source "$root/scripts/setup_linux.sh"
tool_python=$(openamika_tool_python)
brain_python=$(openamika_brain_python "$tool_python" "$root")
if [[ ! -f $brain_python || ! -x $brain_python ]]; then
    printf 'Cannot run the brain Python at %s. Run ./scripts/setup_linux.sh or fix brain_python in settings.json.\n' "$brain_python" >&2
    exit 1
fi
export OPENAMIKA_PAUSE_ON_ERROR=0
exec "$brain_python" -X utf8 "$root/launch.py" "$@"
