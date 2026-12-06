#!/usr/bin/env bash
# Update a git checkout in place and keep its memory and user changes.
set -euo pipefail

root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "$root"
source "$root/scripts/setup_linux.sh"

printf 'OpenAmika update - %s\n' "$root"
if ./stop_openamika.sh --check; then
    :
else
    status=$?
    if (( status == 1 )); then
        printf '%s\n' 'Stop OpenAmika first with ./stop_openamika.sh or Ctrl+C in her terminal.' >&2
    else
        printf '%s\n' 'Could not check whether OpenAmika is running.' >&2
    fi
    exit 1
fi

tool_python=$(openamika_tool_python)
stamp=$(date +%Y%m%d-%H%M)
backup=$("$tool_python" -I - "$root" "$stamp" <<'PY'
import os
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

root = Path(sys.argv[1])
backup_dir = root / "backups"
stamp = sys.argv[2]
items = (
    "memory_f", "brain/memories", "settings.json", "brain/.env", "config/seed.json",
    "config/ollama.json", "config/openai_compat.json", "config/voice_map.json",
    "config/tools.json", "config/messengers.json", "config/build_f.json",
    "config/word_replace.json", "config/llm_roles.json", "brain/scenes.json",
)


def collect(path, files):
    # Do not dereference links into an unrelated user's files or another checkout.
    if path.is_symlink() or path.resolve() != path:
        return
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        for child in path.iterdir():
            collect(child, files)
    elif stat.S_ISREG(mode):
        files.add(path)


try:
    if backup_dir.is_symlink():
        raise OSError("backups/ is a symlink")
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    files = set()
    for item in items:
        collect(root / item, files)
    for path in (root / "brain").glob("*.txt"):
        collect(path, files)
    # A private temporary file, published only once complete. Two updates in the
    # same minute must keep both backups.
    with tempfile.NamedTemporaryFile(dir=backup_dir, suffix=".tmp") as tmp:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(files):
                archive.write(file, file.relative_to(root))
        tmp.flush()
        attempt = 1
        while True:
            suffix = "" if attempt == 1 else f"-{attempt}"
            destination = backup_dir / f"update-{stamp}{suffix}.zip"
            try:
                os.link(tmp.name, destination)
                break
            except FileExistsError:
                attempt += 1
        print(destination)
except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as error:
    sys.exit(f"Could not back up OpenAmika ({error}). Git was left untouched.")
PY
)
printf 'Backed up her memory and your settings: %s\n' "$backup"

if ! top=$(git rev-parse --show-toplevel 2>/dev/null) || [[ $top != "$root" ]]; then
    printf '%s\n' 'This folder is not a git clone, or Git is missing. To update a ZIP installation, see "Updating her" in README.md.' >&2
    exit 2
fi

before=$(git rev-parse HEAD)
dirty=$(git status --porcelain --untracked-files=no)
stash=
if [[ -n $dirty ]]; then
    previous_stash=$(git rev-parse -q --verify refs/stash || true)
    git stash push -m "OpenAmika update $stamp"
    stash=$(git rev-parse -q --verify refs/stash || true)
    if [[ -z $stash || $stash == "$previous_stash" ]]; then
        printf '%s\n' 'Git did not save a new stash. The update stopped before pulling.' >&2
        exit 1
    fi
    printf 'Your changes are saved in stash %s.\n' "$stash"
fi

pulled=1
git pull --ff-only || pulled=0
if [[ -n $stash ]]; then
    stash_list=$(git stash list --format='%H %gd')
    stash_ref=
    while read -r hash ref; do
        if [[ $hash == "$stash" ]]; then
            stash_ref=$ref
            break
        fi
    done <<< "$stash_list"
    if [[ -z $stash_ref ]]; then
        printf 'Could not locate stash %s in the stash list. The backup is at %s.\n' "$stash" "$backup" >&2
        exit 1
    fi
    pop_options=()
    if (( ! pulled )); then
        pop_options+=(--index)
    fi
    if ! git stash pop "${pop_options[@]}" "$stash_ref"; then
        # The stash is kept by Git on conflict. Restore its exact contents for
        # unmerged paths, including deletions, without resetting other paths.
        if [[ -z $(git diff --name-only --diff-filter=U) ]]; then
            printf 'Could not restore your changes. They are still in git stash %s.\n' "$stash" >&2
            exit 1
        fi
        printf '%s\n' 'The update changed these files too. Keeping your versions:'
        while IFS= read -r -d '' file; do
            printf '  %s\n' "$file"
            if git cat-file -e "$stash:$file" 2>/dev/null; then
                git restore --source="$stash" --staged --worktree -- ":(literal)$file"
            else
                git rm -f -- ":(literal)$file"
            fi
            git restore --staged -- ":(literal)$file"
        done < <(git diff --name-only --diff-filter=U -z)
        printf 'Git also kept your stash %s.\n' "$stash"
    fi
fi
if (( ! pulled )); then
    printf '%s\n' 'git pull --ff-only failed. Your memory and settings are in the backup above.' >&2
    exit 1
fi

changed_core=$(git diff --name-only "$before" HEAD -- brain/requirements.txt brain/requirements-embedder.txt \
    speech/requirements.txt vision/requirements.txt)
changed_voice=$(git diff --name-only "$before" HEAD -- vendor/tts-engine/requirements-tts.txt \
    scripts/MekaHime_Amika.manifest.json scripts/setup_tts.py)
status=0
printf '\n%s\n' 'Checking her setup...'
if ! ./scripts/setup_linux.sh --check || [[ -n $changed_core ]]; then
    ./scripts/setup_linux.sh --no-token-prompt || status=1
fi
if brain_python=$(openamika_brain_python "$tool_python" "$root"); then
    if [[ -x $brain_python && -f $brain_python ]]; then
        if ! "$brain_python" -X utf8 scripts/setup_tts.py --verify || [[ -n $changed_voice ]]; then
            printf '%s\n' 'Running the voice setup. Read the license and decide whether to accept if the setup asks.'
            "$brain_python" -X utf8 scripts/setup_tts.py || status=1
        fi
    else
        printf 'Cannot run the voice setup with %s. Run ./scripts/setup_linux.sh or fix brain_python in settings.json.\n' "$brain_python" >&2
        status=1
    fi
else
    status=1
fi
if (( status )); then
    printf 'Git updated, but setup needs attention. Her memory backup: %s\n' "$backup" >&2
    exit "$status"
fi
printf '\nUpdated. Start her with ./start_openamika.sh. Her memory backup: %s\n' "$backup"
