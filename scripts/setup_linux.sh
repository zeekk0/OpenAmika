#!/usr/bin/env bash
# Find a supported Python and run the core setup with every option passed through.

openamika_has_venv() {
    "$1" -I -c 'import venv' >/dev/null 2>&1 &&
    "$1" -I -m ensurepip --version >/dev/null 2>&1
}

openamika_find_python() {
    local require_venv=${1:-0} minor name candidate prefix manager no_venv=""
    for minor in 3.11 3.12; do
        for name in "python$minor" python3 python uv pyenv mise; do
            case "$name" in
                uv)
                    candidate=$(uv python find --managed-python --no-python-downloads --no-project "$minor" 2>/dev/null) || continue
                    ;;
                pyenv|mise)
                    if [[ $name == pyenv ]]; then
                        manager=$(pyenv latest "$minor" 2>/dev/null) || continue
                        prefix=$(pyenv prefix "$manager" 2>/dev/null) || continue
                    else
                        prefix=$(mise where "python@$minor" 2>/dev/null) || continue
                    fi
                    candidate="$prefix/bin/python$minor"
                    ;;
                *) candidate=$(command -v "$name" 2>/dev/null) || continue ;;
            esac
            if "$candidate" -I -c 'import sys; sys.exit(".".join(map(str, sys.version_info[:2])) != sys.argv[1])' "$minor" 2>/dev/null; then
                if (( ! require_venv )) || openamika_has_venv "$candidate"; then
                    printf '%s\n' "$candidate"
                    return 0
                fi
                if [[ -z $no_venv ]]; then
                    no_venv=$candidate
                fi
            fi
        done
    done
    if [[ -n $no_venv ]]; then
        printf '%s\n' "$no_venv"
        return 2
    fi
    return 1
}

openamika_python_hint() {
    local minor=${1:-3.11}
    printf '%s\n' \
        "Ubuntu/Debian (where available): sudo apt install git python$minor python$minor-venv" \
        "Ubuntu 24.04: sudo apt install git python3.12 python3.12-venv" \
        "Arch: sudo pacman -S git uv, then uv python install $minor" \
        "With uv installed on any distro: uv python install $minor" >&2
}

# The desktop scripts only need the standard library. Use the system Python when present,
# including on distros whose system Python is newer than the app supports.
openamika_tool_python() {
    local name candidate
    for name in python3 python; do
        candidate=$(command -v "$name" 2>/dev/null) || continue
        if "$candidate" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    if [[ -n ${root:-} && -x $root/envs/brain/bin/python ]] &&
       "$root/envs/brain/bin/python" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
        printf '%s\n' "$root/envs/brain/bin/python"
        return 0
    fi
    if openamika_find_python; then
        return 0
    fi
    printf '%s\n' 'OpenAmika needs Python to read its settings and manage the checkout.' >&2
    openamika_python_hint
    return 1
}

openamika_brain_python() {
    "$1" -I - "$2" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
try:
    settings = json.loads((root / "settings.json").read_text(encoding="utf-8-sig"))
except FileNotFoundError:
    settings = {}
except (OSError, ValueError):
    sys.exit("Could not read settings.json. Fix it before starting OpenAmika.")
configured = settings.get("brain_python") if isinstance(settings, dict) else None
print(root / (configured if isinstance(configured, str) and configured else "envs/brain/bin/python"))
PY
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail

    caller_dir=$PWD
    root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
    cd -- "$root"
    if [[ ! -f launch.py || ! -f scripts/setup_core.py ]]; then
        printf '%s\n' '[setup] This script belongs in the scripts folder of OpenAmika.' >&2
        exit 1
    fi
    if ! command -v git >/dev/null; then
        printf '%s\n' '[setup] Git is required. Ubuntu/Debian: sudo apt install git; Arch: sudo pacman -S git.' >&2
        exit 1
    fi
    # Read-only checks and explicit interpreter overrides do not need this Python's venv.
    needs_venv=1
    for arg in "$@"; do
        case "$arg" in
            --check|-h|--help|--python|--python=*) needs_venv=0 ;;
        esac
    done

    if (( needs_venv )); then
        rc=0
        python=$(openamika_find_python 1) || rc=$?
        if (( rc == 2 )); then
            minor=$("$python" -I -c 'import sys; print(".".join(map(str, sys.version_info[:2])))')
            printf '[setup] %s cannot create a venv with pip. Install its venv support and try again.\n' "$python" >&2
            openamika_python_hint "$minor"
            exit 1
        elif (( rc != 0 )); then
            printf '%s\n' '[setup] Python 3.11 (preferred) or 3.12 was not found.' >&2
            openamika_python_hint
            exit 1
        fi
    elif ! python=$(openamika_find_python) && ! python=$(openamika_tool_python); then
        exit 1
    fi

    export OPENAMIKA_CALLER_DIR="$caller_dir" OPENAMIKA_CALLER_SHELL=bash
    exec "$python" -B -X utf8 "$root/scripts/setup_core.py" "$@"
fi
