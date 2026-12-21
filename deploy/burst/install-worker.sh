#!/bin/bash
# Install the burst worker on a clean Ubuntu 24.04 server (the snapshot build server). Run as root from a checkout:
#
#   sudo bash deploy/burst/install-worker.sh
#
# What it does (docs/runbooks/BURST_WORKER.md has the full procedure around it):
#   1. applies the pending OS updates, installs the system packages, creates the `metis` user and the directories;
#   2. copies backend/, admet/, qsarkit/ and docs/legal/ to /opt/metis (root-owned: the worker can read and run, never change it);
#   3. builds /opt/metis/venv (system Python 3.12; torch CPU first, then the same four requirements files as the API image,
#      held to deploy/burst/pip-constraints.txt) and runs `pip check`;
#   4. builds /opt/metis/mdenv from the explicit lock deploy/burst/tools-environment.lock with a checksummed micromamba, which
#      is removed again afterwards;
#   5. installs the systemd unit (not enabled) and switches off unattended upgrades, so the snapshot never changes by itself.
# It does NOT copy model files, create the TLS key (make-worker-cert.sh does), or write /etc/metis-burst.env.
set -euo pipefail

MICROMAMBA_VERSION=2.10.0-0
MICROMAMBA_SHA256=701f39c06f8e6a670a0e186c8479b9e5c0502a2f0cda6cef65d83bdd2875e8bd
TORCH_INDEX=https://download.pytorch.org/whl/cpu

SRC=$(cd "$(dirname "$0")/../.." && pwd)
OPT=/opt/metis
export DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
. /etc/os-release
[ "${ID:-}" = ubuntu ] && [ "${VERSION_ID:-}" = 24.04 ] || { echo "this installer is for Ubuntu 24.04 (found ${PRETTY_NAME:-unknown})" >&2; exit 1; }
for f in requirements.txt requirements-md.txt admet/requirements.txt deploy/requirements-admet-cpu.txt \
         deploy/burst/pip-constraints.txt deploy/burst/tools-environment.lock deploy/burst/metis-worker.service; do
    [ -f "$SRC/$f" ] || { echo "missing $SRC/$f (run from a complete checkout)" >&2; exit 1; }
done

echo "== 1. system packages"
apt-get update -qq
apt-get -y -qq upgrade
# python3-dev and build-essential: ParmEd has no wheel for this Python and is built from source (a C++ extension).
# libgomp1: the OpenMP runtime torch and sqm use. libx11-6, libxext6, libxrender1, libexpat1: the RDKit wheel's drawing module and
# chemprop's cuik_molmaker link against them (a clean server has none, and `import chemprop` fails without them).
# curl and ca-certificates: the two downloads below.
apt-get -y -qq --no-install-recommends install ca-certificates curl openssl python3 python3-venv python3-dev build-essential \
    libgomp1 libx11-6 libxext6 libxrender1 libexpat1
py=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
[ "$py" = 3.12 ] || { echo "system python is $py, expected 3.12" >&2; exit 1; }

id metis >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin metis
install -d -o root -g root -m 0755 "$OPT"
install -d -o metis -g metis -m 0700 /var/lib/metis-worker
install -d -o root -g metis -m 0750 /etc/metis

echo "== 2. code"
# no model files (they are copied in a separate, checked step), no caches
tar -C "$SRC" --exclude='__pycache__' --exclude='admet/registry/artifacts/*' --exclude='admet/registry/manifest.json' \
    -cf - backend admet qsarkit docs/legal | tar -C "$OPT" --no-same-owner --no-same-permissions -xf -
chown -R root:root "$OPT"
chmod -R go-w "$OPT"

echo "== 3. venv"
python3 -m venv "$OPT/venv"
PIP="$OPT/venv/bin/pip"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
grep -v '^pytest' "$SRC/admet/requirements.txt" > "$tmp/admet-runtime.txt"  # its test-only pin, as in deploy/Dockerfile
torch=$(grep -E '^torch==' "$SRC/deploy/requirements-admet-cpu.txt")
"$PIP" install --quiet --index-url "$TORCH_INDEX" -c "$SRC/deploy/burst/pip-constraints.txt" "$torch"
"$PIP" install --quiet -c "$SRC/deploy/burst/pip-constraints.txt" \
    -r "$SRC/requirements.txt" -r "$SRC/requirements-md.txt" -r "$tmp/admet-runtime.txt" -r "$SRC/deploy/requirements-admet-cpu.txt"
"$PIP" check
"$PIP" freeze > "$OPT/venv-freeze.txt"

echo "== 4. tools (explicit conda lock)"
mm="$tmp/micromamba"
curl -fsSL -o "$mm" "https://github.com/mamba-org/micromamba-releases/releases/download/$MICROMAMBA_VERSION/micromamba-linux-64"
echo "$MICROMAMBA_SHA256  $mm" | sha256sum -c -
chmod 0755 "$mm"
MAMBA_ROOT_PREFIX="$tmp/mamba-root" "$mm" create --yes --quiet --prefix "$OPT/mdenv" --file "$SRC/deploy/burst/tools-environment.lock"
chown -R root:root "$OPT/mdenv"

echo "== 5. unit, and no unattended changes to the snapshot"
install -m 0644 -o root -g root "$SRC/deploy/burst/metis-worker.service" /etc/systemd/system/metis-worker.service
# not enabled: cloud-init enables it at boot, after it has written /etc/metis-burst.env
printf 'APT::Periodic::Update-Package-Lists "0";\nAPT::Periodic::Unattended-Upgrade "0";\n' > /etc/apt/apt.conf.d/20auto-upgrades
for u in apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service unattended-upgrades.service; do
    ln -sf /dev/null "/etc/systemd/system/$u"  # what `systemctl mask` does, and it also works without a running systemd
done
if [ -d /run/systemd/system ]; then systemctl daemon-reload; fi

echo "done. Next: sh deploy/burst/make-worker-cert.sh, copy the models, then bash deploy/burst/verify-worker.sh"
