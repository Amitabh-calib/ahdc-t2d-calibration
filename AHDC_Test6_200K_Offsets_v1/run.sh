#!/bin/sh
set -eu
pack_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -n "${TEST6_PYTHON:-}" ]; then
    test6_python=$TEST6_PYTHON
elif [ -x "$pack_dir/../ahdc_t2d_v2_python/bin/python" ]; then
    test6_python="$pack_dir/../ahdc_t2d_v2_python/bin/python"
else
    test6_python=python3
fi
exec "$test6_python" -B "$pack_dir/run.py" "$@"
