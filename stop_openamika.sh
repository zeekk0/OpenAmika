#!/usr/bin/env bash
# Stop the launcher and services belonging to this checkout. --check only inspects.
set -euo pipefail

root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if (( $# == 0 )); then
    flag=--stop
elif (( $# == 1 )) && [[ $1 == --check ]]; then
    flag=--is-running
else
    printf '%s\n' 'Usage: ./stop_openamika.sh [--check]' >&2
    exit 2
fi

python=$root/envs/brain/bin/python
if [[ ! -f $python || ! -x $python ]]; then
    python=$(command -v python3 || true)
fi
if [[ -z $python ]]; then
    printf '%s\n' 'OpenAmika needs Python 3 to stop or check its processes.' >&2
    exit 2
fi
export OPENAMIKA_PAUSE_ON_ERROR=0
exec "$python" -I -X utf8 "$root/launch.py" "$flag"
