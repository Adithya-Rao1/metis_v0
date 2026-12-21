#!/bin/bash
# Check an installed worker (run as root on the snapshot build server; read-only apart from its own scratch folder):
#
#   bash deploy/burst/verify-worker.sh            after install-worker.sh, make-worker-cert.sh and the model copy
#   bash deploy/burst/verify-worker.sh --final    the same plus "is this server clean enough to snapshot" (run last)
#   bash deploy/burst/verify-worker.sh --final --manifest-sha256 HEX
#                                                 also require the installed model manifest to have this sha256
#                                                 (`sha256sum deploy/registry/manifest.json` on the API host)
#
# --final requires the model manifest: a missing, malformed or empty one, one that fails hash validation of any bundle, or one that
# differs from --manifest-sha256 fails the run. Without --final a missing manifest is only noted (models are copied in a separate
# step), but a manifest that is there is always checked.
#
# It reads PATH, AMBERHOME and METIS_FPOCKET from the INSTALLED unit file and runs every program with exactly that environment
# (env -i, as the service user), so it cannot pass with a layout the unit does not describe. Prints PASS/FAIL per check and
# exits non-zero if anything failed. The tool checks download 1C3W from RCSB (a small membrane protein) and need network.
set -uo pipefail

FINAL=0; EXPECT_SHA=""; EXPECT_ARG=0
while [ $# -gt 0 ]; do
    case "$1" in
        --final) FINAL=1 ;;
        --manifest-sha256) shift; EXPECT_SHA=${1:-}; EXPECT_ARG=1 ;;
        --manifest-sha256=*) EXPECT_SHA=${1#*=}; EXPECT_ARG=1 ;;
        *) echo "usage: verify-worker.sh [--final] [--manifest-sha256 HEX]" >&2; exit 2 ;;
    esac
    [ $# -gt 0 ] && shift
done
EXPECT_SHA=$(printf '%s' "$EXPECT_SHA" | tr 'A-F' 'a-f')
if [ "$EXPECT_ARG" = 1 ] && ! printf '%s' "$EXPECT_SHA" | grep -qE '^[0-9a-f]{64}$'; then
    echo "--manifest-sha256 needs the 64 hex digits of a sha256" >&2; exit 2
fi
UNIT=/etc/systemd/system/metis-worker.service
OPT=/opt/metis
fails=0
ok()   { echo "PASS  $1"; }
bad()  { echo "FAIL  $1"; fails=$((fails + 1)); }
chk()  { if "${@:2}" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }
uenv() { sed -n "s/^Environment=$1=//p" "$UNIT" | tail -1; }

[ -f "$UNIT" ] || { echo "FAIL  $UNIT is not installed"; exit 1; }
UPATH=$(uenv PATH); AMBER=$(uenv AMBERHOME); FPOCKET=$(uenv METIS_FPOCKET)
echo "unit environment: PATH=$UPATH AMBERHOME=$AMBER METIS_FPOCKET=$FPOCKET"
W=$(mktemp -d); chown metis:metis "$W"; trap 'rm -rf "$W"' EXIT
RUN() { (cd "${RUNDIR:-$W}" && runuser -u metis -- env -i HOME="$W" LANG=C.UTF-8 PATH="$UPATH" AMBERHOME="$AMBER" METIS_FPOCKET="$FPOCKET" "$@"); }

echo "== layout and permissions"
. /etc/os-release; [ "$VERSION_ID" = 24.04 ] && ok "Ubuntu 24.04" || bad "Ubuntu 24.04 (found $PRETTY_NAME)"
[ "$("$OPT/venv/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')" = 3.12 ] && ok "venv is Python 3.12" || bad "venv is Python 3.12"
[ "$(stat -c %U:%G "$OPT")" = root:root ] && ok "/opt/metis is root:root" || bad "/opt/metis is root:root"
chk "worker cannot write to /opt/metis" bash -c "! runuser -u metis -- test -w $OPT && ! runuser -u metis -- test -w $OPT/venv && ! runuser -u metis -- test -w $OPT/mdenv"
chk "worker can write to /var/lib/metis-worker" runuser -u metis -- test -w /var/lib/metis-worker
[ ! -e "$OPT/tools-bin" ] && ok "no tools-bin symlink directory" || bad "no tools-bin symlink directory"
if [ -e /etc/metis/worker-key.pem ]; then
    # exact owner, group and mode (stat's %a is the plain octal mode: 600 is 0600 and nothing else, 640 or 400 would not match)
    [ "$(stat -c '%U:%G %a' /etc/metis/worker-key.pem)" = "metis:metis 600" ] && ok "key is metis:metis 0600" || bad "key is metis:metis 0600"
    [ "$(stat -c '%U:%G %a' /etc/metis)" = "root:metis 750" ] && ok "/etc/metis is root:metis 0750" || bad "/etc/metis is root:metis 0750"
    chk "key and certificate are regular files, not links" bash -c "[ -f /etc/metis/worker-key.pem ] && [ ! -L /etc/metis/worker-key.pem ] && [ -f /etc/metis/worker-cert.pem ] && [ ! -L /etc/metis/worker-cert.pem ]"
    chk "/etc/metis holds only worker-key.pem and worker-cert.pem" bash -c "[ \"\$(ls -A /etc/metis | sort | tr '\\n' ' ')\" = 'worker-cert.pem worker-key.pem ' ]"
    [ "$(stat -c '%U:%G %a' /etc/metis/worker-cert.pem)" = "root:root 644" ] && ok "certificate is root:root 0644" || bad "certificate is root:root 0644"
    chk "certificate and key belong together" bash -c "[ \"\$(openssl x509 -in /etc/metis/worker-cert.pem -noout -pubkey | sha256sum)\" = \"\$(openssl pkey -in /etc/metis/worker-key.pem -pubout | sha256sum)\" ]"
    chk "certificate has the name, CA:TRUE and serverAuth" bash -c "openssl x509 -in /etc/metis/worker-cert.pem -noout -ext subjectAltName,basicConstraints,extendedKeyUsage | grep -q 'DNS:metis-worker' && openssl x509 -in /etc/metis/worker-cert.pem -noout -ext basicConstraints,extendedKeyUsage | grep -q 'CA:TRUE' && openssl x509 -in /etc/metis/worker-cert.pem -noout -ext extendedKeyUsage | grep -q 'TLS Web Server'"
else
    bad "TLS key and certificate exist in /etc/metis (run make-worker-cert.sh)"
fi
chk "unit is installed but not enabled" bash -c "[ ! -e /etc/systemd/system/multi-user.target.wants/metis-worker.service ]"
chk "unit has no ordering after cloud-init" bash -c "! grep -E '^(After|Requires|Wants|BindsTo)=.*cloud-' $UNIT"
chk "no /etc/metis-burst.env in the snapshot" bash -c "[ ! -e /etc/metis-burst.env ]"
chk "unattended upgrades are off" bash -c "grep -q 'Unattended-Upgrade \"0\"' /etc/apt/apt.conf.d/20auto-upgrades && [ \"\$(readlink /etc/systemd/system/apt-daily-upgrade.timer)\" = /dev/null ]"

echo "== the programs, with the unit's own PATH and AMBERHOME"
bin_ok=1
for t in python tleap antechamber sqm parmchk2 packmol packmol-memgen memembed fpocket pdb2pqr; do
    p=$(RUN sh -c "command -v $t" 2>/dev/null)
    case "$t:$p" in
        python:"$OPT/venv/bin/"*|pdb2pqr:"$OPT/venv/bin/"*) ;;
        python:*|pdb2pqr:*) bin_ok=0; echo "      $t resolves to '$p', expected the venv" ;;
        *:"$OPT/mdenv/bin/"*) ;;
        *) bin_ok=0; echo "      $t resolves to '${p:-nothing}', expected $OPT/mdenv/bin" ;;
    esac
done
[ $bin_ok = 1 ] && ok "every program resolves to the venv or the real mdenv/bin (no symlinks)" || bad "every program resolves to the venv or the real mdenv/bin"
[ -x "$FPOCKET" ] && ok "METIS_FPOCKET is an executable file" || bad "METIS_FPOCKET is an executable file"
chk "no conda python ahead of the venv's" bash -c "[ \"\$(runuser -u metis -- env -i PATH='$UPATH' sh -c 'command -v python')\" = $OPT/venv/bin/python ]"

cat > "$W/mk.py" <<'PY'
from rdkit import Chem
from rdkit.Chem import AllChem
m = Chem.AddHs(Chem.MolFromSmiles("CCO")); AllChem.EmbedMolecule(m, randomSeed=7); AllChem.MMFFOptimizeMolecule(m)
Chem.MolToMolFile(m, "eth.sdf"); Chem.MolToPDBFile(m, "eth.pdb")
PY
printf 'source leaprc.protein.ff19SB\nsource leaprc.gaff2\nsource leaprc.water.tip3p\nquit\n' > "$W/leap1.in"
printf 'source leaprc.gaff2\nloadamberparams eth.frcmod\nLIG = loadmol2 eth.mol2\ncheck LIG\nsaveamberparm LIG eth.prmtop eth.inpcrd\nquit\n' > "$W/leap2.in"
printf 'tolerance 2.0\nfiletype pdb\noutput pm_out.pdb\nstructure eth.pdb\n  number 10\n  inside box 0. 0. 0. 20. 20. 20.\nend structure\n' > "$W/pm.inp"
chown -R metis:metis "$W"

RUN python mk.py >/dev/null 2>&1 && ok "rdkit builds the test ligand" || bad "rdkit builds the test ligand"
RUN tleap -f leap1.in > "$W/t1.log" 2>&1; grep -q "Errors = 0" "$W/t1.log" && ok "tleap loads ff19SB, gaff2 and tip3p" || bad "tleap loads ff19SB, gaff2 and tip3p"
RUN antechamber -i eth.sdf -fi sdf -o eth.mol2 -fo mol2 -c bcc -nc 0 -at gaff2 -rn LIG -pf y > "$W/ante.log" 2>&1; [ -s "$W/eth.mol2" ] && ok "antechamber AM1-BCC charges (runs sqm)" || bad "antechamber AM1-BCC charges (runs sqm)"
RUN parmchk2 -i eth.mol2 -f mol2 -o eth.frcmod -s gaff2 > "$W/pc.log" 2>&1; [ -s "$W/eth.frcmod" ] && ok "parmchk2" || bad "parmchk2"
RUN tleap -f leap2.in > "$W/t2.log" 2>&1; [ -s "$W/eth.prmtop" ] && ok "tleap builds a ligand prmtop" || bad "tleap builds a ligand prmtop"
RUN packmol < "$W/pm.inp" > "$W/pm.log" 2>&1; [ -s "$W/pm_out.pdb" ] && ok "packmol packs ten ethanol" || bad "packmol packs ten ethanol"
RUN packmol-memgen --help >/dev/null 2>&1 && ok "packmol-memgen --help" || bad "packmol-memgen --help"
if curl -fsSL https://files.rcsb.org/download/1C3W.pdb | grep '^ATOM' > "$W/prot.pdb" && [ -s "$W/prot.pdb" ]; then
    chown metis:metis "$W/prot.pdb"
    RUN memembed -o emb.pdb prot.pdb > "$W/me.log" 2>&1; [ "$(grep -c ' CA ' "$W/emb.pdb" 2>/dev/null)" = "$(grep -c ' CA ' "$W/prot.pdb")" ] && ok "memembed orients 1C3W" || bad "memembed orients 1C3W"
    RUN fpocket -f prot.pdb > "$W/fp.log" 2>&1; [ "$(grep -c '^Pocket' "$W/prot_out/prot_info.txt" 2>/dev/null)" -ge 1 ] && ok "fpocket finds pockets in 1C3W" || bad "fpocket finds pockets in 1C3W"
    RUN pdb2pqr --ff AMBER --keep-chain prot.pdb out.pqr > "$W/pq.log" 2>&1; [ -s "$W/out.pqr" ] && ok "pdb2pqr on 1C3W" || bad "pdb2pqr on 1C3W"
else
    bad "download 1C3W from RCSB (memembed, fpocket and pdb2pqr were not run)"
fi
# a short bilayer with the loop counts the repo uses would take minutes; --help above plus packmol itself cover resolution

echo "== Python environment"
RUNDIR="$OPT" RUN "$OPT/venv/bin/python" -c "
import sys, torch, chemprop, lightning, rdkit, numpy, scipy, sklearn, pandas, parmed, MDAnalysis, gemmi, matplotlib, fastapi, uvicorn
import backend.burst.worker_main
from backend.mdprep import tools
assert torch.version.cuda is None, 'CUDA torch'
print('python', sys.version.split()[0], 'torch', torch.__version__, 'parmed', parmed.__version__)
miss = tools.missing(tools.PREP_NEEDS) + tools.missing(tools.ANALYSIS_NEEDS)
print('repo tools check, missing:', miss); sys.exit(1 if miss else 0)
" > "$W/py.log" 2>&1 && ok "imports, CPU-only torch, backend.burst.worker_main, repo tool check" || { bad "imports, CPU-only torch, worker_main, repo tool check"; tail -5 "$W/py.log"; }
chk "pip check is clean" "$OPT/venv/bin/pip" check
chk "parmed is the compiled build" "$OPT/venv/bin/python" -c "import parmed, glob, os; assert glob.glob(os.path.dirname(parmed.__file__) + '/**/*.so', recursive=True)"

echo "== models"
MANIFEST="$OPT/admet/registry/manifest.json"
if [ -e "$MANIFEST" ] || [ -L "$MANIFEST" ]; then
    # a root-owned regular file that the worker and everyone else cannot change: the API host refuses answers of any other version
    chk "manifest is a regular file, root:root, not writable by group or others" \
        bash -c "[ -n \"\$(find '$MANIFEST' -maxdepth 0 -type f -user root -group root ! -perm /022)\" ]"
    SHA=$(sha256sum "$MANIFEST" 2>/dev/null | cut -d' ' -f1)
    echo "      manifest sha256: ${SHA:-unreadable}"
    if [ "$EXPECT_ARG" = 1 ]; then
        [ "$SHA" = "$EXPECT_SHA" ] && ok "manifest sha256 equals the expected one" || bad "manifest sha256 equals the expected one (expected $EXPECT_SHA)"
    fi
    if RUNDIR="$OPT" RUN "$OPT/venv/bin/python" - > "$W/manifest.log" 2>&1 <<'MANIFESTCHECK'
import json
m = json.load(open("admet/registry/manifest.json"))
assert isinstance(m, dict), "the manifest is not a JSON object"
models = m.get("models")
assert isinstance(models, dict) and models, "the manifest lists no models"
need = ("bundle_dir", "weights_sha256", "bundle_sha256", "model_version_id", "card")
for ep, e in models.items():
    assert isinstance(e, dict) and all(k in e for k in need), "incomplete manifest entry: " + str(ep)
print(len(models), "models:", ", ".join(sorted(models)))
MANIFESTCHECK
    then ok "manifest is a JSON object that lists at least one complete model entry"; sed -n 1p "$W/manifest.log" | sed 's/^/      /'
    else bad "manifest is a JSON object that lists at least one complete model entry"; tail -3 "$W/manifest.log"; fi
    chk "every bundle passes hash validation through the repo loader" bash -c "cd $OPT && runuser -u metis -- env -i PATH='$UPATH' $OPT/venv/bin/python -c \"
from admet.registry.registry import FileModelRegistry
r = FileModelRegistry(); [r._bundle(c.endpoint) for c in r.list_models()]\""
elif [ $FINAL = 1 ] || [ "$EXPECT_ARG" = 1 ]; then
    bad "model manifest is installed ($MANIFEST)"
else
    echo "      no manifest installed (models are copied in a separate step; --final requires it)"
fi

if [ $FINAL = 1 ]; then
    echo "== clean enough to snapshot"
    chk "no authorized_keys for root or any user" bash -c "! find /root /home -name authorized_keys -size +0 2>/dev/null | grep -q ."
    chk "no shell history, .lesshst or .viminfo" bash -c "! find /root /home /opt/metis /var/lib/metis-worker -maxdepth 2 \( -name '.*_history' -o -name .lesshst -o -name .viminfo \) 2>/dev/null | grep -q ."
    chk "no ssh private keys or .ssh folders for metis" bash -c "[ ! -e \"\$(getent passwd metis | cut -d: -f6)/.ssh\" ] && ! find / -xdev -name 'id_*' -path '*.ssh*' 2>/dev/null | grep -q ."
    # every home folder (the passwd database, /root, /home/*) and the job folder; a .ssh folder or a credentials file is a leftover
    # from building the server, and a snapshot would hand it to every worker
    HOMES=$( { getent passwd | cut -d: -f6; echo /root; ls -d /home/* 2>/dev/null; echo /var/lib/metis-worker; } | sort -u)
    LEFT=$(for h in $HOMES; do [ -d "$h" ] || continue
        for f in .ssh .netrc .git-credentials .pgpass .pypirc .npmrc .aws .azure .kube .gnupg .docker/config.json .config/gcloud .config/gh .config/hcloud; do
            [ -e "$h/$f" ] && echo "$h/$f"; done; done)
    [ -z "$LEFT" ] && ok "no .ssh folder or credentials file in any home folder" || bad "no .ssh folder or credentials file in any home folder (found: $(echo $LEFT))"
    # content, not names: the venv ships certifi's cacert.pem (public) and packages whose documentation quotes a key header. A key
    # is a header line followed by base64 body lines (or the same with escaped newlines in JSON); PuTTY, OpenSSH, PGP and PKCS#8
    # keys all match (no {n,} intervals: Ubuntu's mawk takes them literally). Binary stores (.p12, .pfx, .jks) and id_* files are found by name.
    has_pem_key() { grep -qE '^PuTTY-User-Key-File' "$1" || grep -qE -e '-----BEGIN [A-Z ]*PRIVATE KEY-----\\n[A-Za-z0-9+/]{40}' "$1" ||
        awk '/-----BEGIN [A-Z ]*PRIVATE KEY-----/ {h=1; next} /-----END/ {h=0} h && length($0) >= 40 && /^[ \t]*[A-Za-z0-9+\/=]+[ \t]*$/ {f=1; exit} END {exit !f}' "$1"; }
    KEYS=$(grep -rIl -e '-----BEGIN [A-Z ]*PRIVATE KEY' -e '^PuTTY-User-Key-File' "$OPT" 2>/dev/null | while IFS= read -r f; do has_pem_key "$f" && echo "$f"; done
        find "$OPT" \( -name '*.p12' -o -name '*.pfx' -o -name '*.jks' -o -name 'id_rsa*' -o -name 'id_ed25519*' -o -name 'id_ecdsa*' \) 2>/dev/null)
    [ -z "$KEYS" ] && ok "no private key material under /opt/metis" || bad "no private key material under /opt/metis (found: $(echo $KEYS))"
    # config-like places only: the application source legitimately contains these variable names
    chk "no Hetzner token or burst secret on disk" bash -c "! { grep -rIl -e 'METIS_BURST_HCLOUD_TOKEN=.' -e 'METIS_BURST_SECRET=.' /etc /root /home /tmp /var/lib/metis-worker /var/lib/cloud; find /opt/metis -maxdepth 1 -type f -exec grep -Il -e 'METIS_BURST_SECRET=.' -e 'METIS_BURST_HCLOUD_TOKEN=.' {} +; } 2>/dev/null | grep -q ."
    chk "the only private key is /etc/metis/worker-key.pem" bash -c "[ \"\$(grep -rIl -e '-----BEGIN [A-Z ]*PRIVATE KEY-----' /etc /root /home /tmp /var/lib/metis-worker /var/lib/cloud 2>/dev/null | grep -v -e '^/etc/ssl/private/' -e '^/etc/ssh/ssh_host_' | tr '\\n' ' ')\" = '/etc/metis/worker-key.pem ' ]"
    chk "job folder is empty" bash -c "[ -z \"\$(ls -A /var/lib/metis-worker)\" ]"
    chk "machine-id is empty (so each worker gets its own)" bash -c "[ ! -s /etc/machine-id ]"
    chk "cloud-init state and logs are cleaned" bash -c "[ ! -d /var/lib/cloud/instances ] || [ -z \"\$(ls -A /var/lib/cloud/instances)\" ]"
fi

echo
[ $fails = 0 ] && echo "ALL CHECKS PASSED" || echo "$fails CHECK(S) FAILED"
exit $((fails > 0))
