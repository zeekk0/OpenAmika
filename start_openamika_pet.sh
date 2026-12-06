#!/usr/bin/env bash
# Start OpenAmika with her desktop pet window instead of the browser page (launch.py --pet, pet.py).
set -euo pipefail

root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
exec "$root/start_openamika.sh" --pet "$@"
