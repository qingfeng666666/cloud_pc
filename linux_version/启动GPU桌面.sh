#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "$0")" && pwd)"
OWNER="$(id -un)"
exec sudo systemd-run --unit=cloud-pc-gpu-desktop --collect --property=Type=exec /usr/bin/python3 "$ROOT/tools/gpu_desktop.py" --user "$OWNER" "$@"
