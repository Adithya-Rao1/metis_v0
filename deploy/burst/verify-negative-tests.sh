#!/bin/bash
# Negative tests for `verify-worker.sh --final`: break a clean, installed worker in one way at a time and require the verifier
# to fail, then undo the break. It changes /etc/metis, /opt/metis and the home folders (and undoes each change), so run it ONLY
# in a throwaway container or VM built with install-worker.sh and make-worker-cert.sh, never on the real snapshot build server:
#
#   METIS_DISPOSABLE_WORKER=1 bash deploy/burst/verify-negative-tests.sh
#
# Exits non-zero if the untouched install does not pass, or if any break goes undetected.
set -uo pipefail

[ "${METIS_DISPOSABLE_WORKER:-}" = 1 ] || { echo "refusing to run: set METIS_DISPOSABLE_WORKER=1 (this breaks and restores files on this machine)" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)
K=/etc/metis/worker-key.pem; C=/etc/metis/worker-cert.pem; D=/etc/metis
n=0; missed=0

final() { bash "$HERE/verify-worker.sh" --final 2>&1; }
echo "== the untouched install must pass"
out=$(final); rc=$?
echo "$out" | grep -E "^FAIL|CHECK|ALL"
[ $rc = 0 ] || { echo "baseline FAILED: fix the install before trusting the negative tests"; exit 1; }

t() { # description, break command, restore command
    n=$((n + 1)); echo "--- [$n] $1"; eval "$2"
    out=$(final); rc=$?
    echo "$out" | grep -E "^FAIL" | cut -c1-170
    if [ $rc != 0 ]; then echo "    verify exit=$rc -> detected"; else echo "    verify exit=$rc -> NOT DETECTED"; missed=$((missed + 1)); fi
    eval "$3"
}

# the TLS files: owner, group, exact mode, links, strays
t "key 0640 (group-readable)"                    "chmod 640 $K"             "chmod 600 $K"
t "key 0644 (world-readable)"                    "chmod 644 $K"             "chmod 600 $K"
t "key 0400 (stricter, but not the exact mode)"  "chmod 400 $K"             "chmod 600 $K"
t "key owned by root:root"                       "chown root:root $K"       "chown metis:metis $K"
t "key group is root (owner metis)"              "chown metis:root $K"      "chown metis:metis $K"
t "certificate 0600"                             "chmod 600 $C"             "chmod 644 $C"
t "certificate 0664 (group-writable)"            "chmod 664 $C"             "chmod 644 $C"
t "certificate owned by metis"                   "chown metis:metis $C"     "chown root:root $C"
t "/etc/metis 0755"                              "chmod 755 $D"             "chmod 750 $D"
t "/etc/metis 0770"                              "chmod 770 $D"             "chmod 750 $D"
t "/etc/metis owned root:root"                   "chown root:root $D"       "chown root:metis $D"
t "/etc/metis owned by metis"                    "chown metis:metis $D"     "chown root:metis $D"
t "a backup copy of the key left in /etc/metis"  "cp -p $K $D/key-backup.pem" "rm -f $D/key-backup.pem"
t "key replaced by a symlink"                    "mv $K /root/real-key.pem; ln -s /root/real-key.pem $K" "rm -f $K; mv /root/real-key.pem $K"
t "key file missing"                             "mv $K /root/gone.pem"     "mv /root/gone.pem $K"

# a private key anywhere under /opt/metis (the worker can read the code tree, and the snapshot copies it to every worker)
PEM=$(openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 2>/dev/null)
t "a PKCS#8 private key planted in the code tree" "printf '%s\n' \"\$PEM\" > /opt/metis/backend/planted.txt"  "rm -f /opt/metis/backend/planted.txt"
t "a private key planted inside the venv"        "printf '%s\n' \"\$PEM\" > /opt/metis/venv/lib/notes.cfg"  "rm -f /opt/metis/venv/lib/notes.cfg"
t "a private key planted in the tools env"       "printf '%s\n' \"\$PEM\" > /opt/metis/mdenv/share-key.dat" "rm -f /opt/metis/mdenv/share-key.dat"
# the marker is built from parts so that this file itself holds no complete key header (the repository hygiene test greps for it)
OSSH="-----BEGIN OPENSSH PRIV""ATE KEY-----"
t "an OpenSSH private key planted"               "printf '%s\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n' \"\$OSSH\" > /opt/metis/ml/deploy.key" "rm -f /opt/metis/ml/deploy.key"
t "a key named id_ed25519 (any content)"         "echo x > /opt/metis/qsarkit/id_ed25519"  "rm -f /opt/metis/qsarkit/id_ed25519"
t "a .p12 keystore planted"                      "echo x > /opt/metis/docs/legal/store.p12" "rm -f /opt/metis/docs/legal/store.p12"

# false positives: a package that quotes a key header in its documentation, or a public bundle, must not fail the verifier
echo "--- control: a documentation mention of a key header (no key body) must NOT fail"
printf '  %s\n  (the header above is only quoted here)\n' "$OSSH" > /opt/metis/docs/legal/NEWS-quote.txt
out=$(final); rc=$?; echo "$out" | grep -E "^FAIL" | cut -c1-170
if [ $rc = 0 ]; then echo "    verify exit=$rc -> correctly passes"; else echo "    verify exit=$rc -> FALSE POSITIVE"; missed=$((missed + 1)); fi
rm -f /opt/metis/docs/legal/NEWS-quote.txt

# leftovers in the user locations
METIS_HOME=$(getent passwd metis | cut -d: -f6)
FAKEHOME=/home/builder  # a home folder that is not in the passwd database: the verifier also reads /home/*
t "root's .ssh folder left behind (empty)"       "mkdir -p /root/.ssh"      "rmdir /root/.ssh"
t "root's authorized_keys left behind"           "mkdir -p /root/.ssh; echo 'ssh-ed25519 AAAA x' > /root/.ssh/authorized_keys" "rm -rf /root/.ssh"
t "a user's .ssh with a private key"             "mkdir -p $FAKEHOME/.ssh; printf '%s\n' \"\$PEM\" > $FAKEHOME/.ssh/id_rsa" "rm -rf $FAKEHOME"
t "known_hosts left in root's .ssh"              "mkdir -p /root/.ssh; echo 'host ssh-ed25519 AAAA' > /root/.ssh/known_hosts" "rm -rf /root/.ssh"
t "a .netrc in root's home"                      "echo 'machine x login y password z' > /root/.netrc" "rm -f /root/.netrc"
t "a Hetzner CLI config in root's home"          "mkdir -p /root/.config/hcloud; echo 'token = \"x\"' > /root/.config/hcloud/cli.toml" "rm -rf /root/.config"
t "an AWS credentials folder in a user's home"   "mkdir -p $FAKEHOME/.aws; echo x > $FAKEHOME/.aws/credentials" "rm -rf $FAKEHOME"
t "a .git-credentials file in the job folder"    "echo 'https://user:pass''@github.com' > /var/lib/metis-worker/.git-credentials" "rm -f /var/lib/metis-worker/.git-credentials"
[ -n "$METIS_HOME" ] && [ -d "$METIS_HOME" ] && t "a .ssh folder in the metis home" "mkdir -p $METIS_HOME/.ssh" "rmdir $METIS_HOME/.ssh"

echo "== everything restored: verify --final must pass again"
final | grep -E "^FAIL|CHECK|ALL"
echo "== SUMMARY: $n breaks, $missed not detected"
[ $missed = 0 ]
