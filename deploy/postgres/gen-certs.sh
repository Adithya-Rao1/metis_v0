#!/bin/sh
# One-shot, idempotent: creates a private CA and a Postgres server certificate for the `postgres` service.
#   TLS_DIR  server key + cert + CA key (postgres-only volume)      default /tls
#   CA_DIR   CA certificate only, shared read-only with the clients default /ca
#   PG_UID   owner of the server key (postgres uid in the official image) default 999
#   PG_HOSTS comma list of DNS names for the server cert            default postgres,localhost
# The server certificate is reissued when it expires in less than RENEW_DAYS (default 30), signed by the same CA, so
# clients that pinned ca.crt keep working. (The check parses openssl's text: its exit status is not reliable across versions.) The CA key never leaves TLS_DIR. Nothing here is a secret in the repo.
set -eu

TLS_DIR="${TLS_DIR:-/tls}"
CA_DIR="${CA_DIR:-/ca}"
PG_UID="${PG_UID:-999}"
PG_HOSTS="${PG_HOSTS:-postgres,localhost}"
RENEW_DAYS="${RENEW_DAYS:-30}"
CA_DAYS="${CA_DAYS:-3650}"
SERVER_DAYS="${SERVER_DAYS:-825}"

umask 077
mkdir -p "$TLS_DIR" "$CA_DIR"

if [ ! -s "$TLS_DIR/ca.key" ] || [ ! -s "$TLS_DIR/ca.crt" ]; then
    openssl genrsa -out "$TLS_DIR/ca.key" 4096 2>/dev/null
    openssl req -x509 -new -key "$TLS_DIR/ca.key" -sha256 -days "$CA_DAYS" \
        -subj "/CN=Metis internal Postgres CA" -out "$TLS_DIR/ca.crt"
    echo "created CA"
fi

renew_s=$((RENEW_DAYS * 86400))
if [ -s "$TLS_DIR/server.crt" ] && [ -s "$TLS_DIR/server.key" ] \
    && openssl x509 -in "$TLS_DIR/server.crt" -noout -checkend "$renew_s" 2>/dev/null | grep -q "will not expire" \
    && openssl verify -CAfile "$TLS_DIR/ca.crt" "$TLS_DIR/server.crt" >/dev/null 2>&1; then
    echo "server certificate still valid for more than $RENEW_DAYS days"
else
    san=""
    first=""
    old_ifs="$IFS"
    IFS=,
    for h in $PG_HOSTS; do
        [ -n "$h" ] || continue
        [ -n "$first" ] || first="$h"
        san="${san:+$san,}DNS:$h"
    done
    IFS="$old_ifs"
    [ -n "$first" ] || { echo "PG_HOSTS is empty" >&2; exit 1; }
    ext="$TLS_DIR/server.ext"
    printf 'subjectAltName=%s\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' "$san" >"$ext"
    openssl genrsa -out "$TLS_DIR/server.key" 3072 2>/dev/null
    openssl req -new -key "$TLS_DIR/server.key" -subj "/CN=$first" -out "$TLS_DIR/server.csr"
    openssl x509 -req -in "$TLS_DIR/server.csr" -CA "$TLS_DIR/ca.crt" -CAkey "$TLS_DIR/ca.key" -CAcreateserial \
        -sha256 -days "$SERVER_DAYS" -extfile "$ext" -out "$TLS_DIR/server.crt" 2>/dev/null
    rm -f "$TLS_DIR/server.csr" "$ext"
    echo "issued server certificate for: $PG_HOSTS"
fi

cp "$TLS_DIR/ca.crt" "$CA_DIR/ca.crt"
chmod 0644 "$CA_DIR/ca.crt"
chmod 0600 "$TLS_DIR/server.key" "$TLS_DIR/ca.key"
chmod 0644 "$TLS_DIR/server.crt" "$TLS_DIR/ca.crt"
# Postgres refuses a key that is group/world readable or not owned by its own user.
if [ "$(id -u)" = "0" ]; then
    chown "$PG_UID:$PG_UID" "$TLS_DIR/server.key" "$TLS_DIR/server.crt"
    chown "root:root" "$TLS_DIR/ca.key"
fi
echo "postgres TLS material ready"
