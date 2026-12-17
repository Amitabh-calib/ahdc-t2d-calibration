#!/bin/sh
# Works from tcsh, bash or zsh when invoked with: sh path/run.sh ...
set -eu
pack_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -n "${TEST6_PYTHON:-}" ]; then
    exec "$TEST6_PYTHON" -B "$pack_dir/run.py" "$@"
fi
if command -v python3 >/dev/null 2>&1; then
    exec python3 -B "$pack_dir/run.py" "$@"
fi
printf '%s\n' 'Python3 is required; set TEST6_PYTHON to a Python3 executable.' >&2
exit 1
