#!/bin/sh
set -eu
here=$(CDPATH='' cd "$(dirname "$0")" && pwd -P)
cd "$here/.."
(cd "$here" && sha256sum -c SHA256SUMS)
exec /usr/bin/python3 -B -u "$here/audit.py"
