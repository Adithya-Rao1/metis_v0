#!/bin/sh
# Make the burst worker's TLS key and certificate. Run once, as root, ON THE SNAPSHOT BUILD SERVER (never on the API host,
# never in CI, never from a checkout you commit). The key stays in the snapshot; only the certificate is copied out, to the
# API host (METIS_BURST_CA_FILE). Nothing here, and nothing in /etc/metis-burst.env, ever holds the private key.
#
#   sh deploy/burst/make-worker-cert.sh [DIR]      DIR defaults to /etc/metis
#
# The certificate is self-signed and valid for the fixed name `metis-worker` (the API host connects by IP address and checks this
# name, see METIS_BURST_TLS_NAME). The extensions make it a valid single-certificate trust anchor for strict X.509 verification
# (Python 3.13 and later turn that on by default): basicConstraints CA:TRUE (critical), keyUsage, extendedKeyUsage serverAuth.
set -eu

DIR=${1:-/etc/metis}
NAME=metis-worker
DAYS=3650

if [ -e "$DIR/worker-key.pem" ] || [ -e "$DIR/worker-cert.pem" ]; then
    echo "refusing to overwrite an existing key or certificate in $DIR" >&2
    exit 1
fi
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }

umask 077
mkdir -p "$DIR"
openssl req -x509 -newkey rsa:3072 -nodes -days "$DAYS" -subj "/CN=$NAME" \
    -addext "subjectAltName=DNS:$NAME" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth" \
    -keyout "$DIR/worker-key.pem" -out "$DIR/worker-cert.pem" 2>/dev/null

# key: readable only by the service user; certificate: public; directory: root, group metis, no access for others
chmod 0600 "$DIR/worker-key.pem"
chmod 0644 "$DIR/worker-cert.pem"
if [ "$(id -u)" = "0" ] && id metis >/dev/null 2>&1; then
    chown metis:metis "$DIR/worker-key.pem"
    chown root:root "$DIR/worker-cert.pem"
    chown root:metis "$DIR"
    chmod 0750 "$DIR"
fi

echo "certificate: $DIR/worker-cert.pem (copy this file, and only this file, to the API host)"
echo "private key: $DIR/worker-key.pem (stays in the snapshot)"
echo "valid until: $(openssl x509 -in "$DIR/worker-cert.pem" -noout -enddate | cut -d= -f2)"
echo "sha256 fingerprint: $(openssl x509 -in "$DIR/worker-cert.pem" -noout -fingerprint -sha256 | cut -d= -f2)"
