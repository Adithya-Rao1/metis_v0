#!/bin/sh
# Copy web/ to build/web for deployment, leaving out Lead Studio (web/lead/) and the developer README. The source stays in the repo.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
out="${1:-$here/build/web}"
rm -rf "$out"
mkdir -p "$out"
(cd "$here/web" && tar -cf - --exclude='./lead' --exclude='./README.md' .) | (cd "$out" && tar -xf -)
echo "$out"
