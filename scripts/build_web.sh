#!/bin/sh
# Copy web/ to build/web for deployment, leaving out Lead Studio (web/lead/). The source stays in the repo.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
out="${1:-$here/build/web}"
rm -rf "$out"
mkdir -p "$out"
(cd "$here/web" && tar -cf - --exclude='./lead' .) | (cd "$out" && tar -xf -)
echo "$out"
