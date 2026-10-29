#!/usr/bin/env bash
# ExecStart of motuz-cert-reload.service (systemd install): makes Traefik load a changed
# certificate from ~/data/certs (own files, or the symlinks to MOTUZ_TLS_CERT_FILE /
# MOTUZ_TLS_KEY_FILE that deploy.sh makes). Started by motuz-cert-reload.path on changes
# and by motuz-cert-reload.timer hourly; does nothing when the files did not change.
#
# Traefik does not watch certificate files, but re-reads them on any change in its file
# provider directory, without a restart and without dropping connections (tested with
# Traefik 3.7): so this touches motuz.yml there, and restarts motuz-traefik only if the
# new certificate is not served afterwards.
#
# Usage: bin/systemd/cert_reload.sh [seconds to wait first, default 15]
set -euo pipefail
source "$(dirname "$0")/_lib.sh"

motuz_paths "$HOME"
STATE="$DATA_DIR/cert-reload.sha256"
DYNAMIC="$REPO_DIR/deployment/docker/traefik/dynamic/motuz.yml"   # --providers.file.directory (traefik_args.py)
CERT="$CERTS_DIR/cert.crt"
KEY="$CERTS_DIR/cert.key"

# Let's Encrypt by Traefik itself: ~/data/certs is not used
[ -z "$(env_get "$SETTINGS" MOTUZ_ACME_DOMAIN)" ] || exit 0

# certbot replaces the live symlinks one after another: let it finish
sleep "${1:-15}"

[ -r "$CERT" ] && [ -r "$KEY" ] || die "$(id -un) cannot read $CERT or $KEY (or what they link to)"
current=$(cat "$CERT" "$KEY" | sha256sum | cut -d' ' -f1)
loaded=$(cat "$STATE" 2>/dev/null || true)
[ "$current" != "$loaded" ] || exit 0
if [ -z "$loaded" ]; then
    # first run: Traefik loaded these files when it started
    echo "$current" > "$STATE"
    exit 0
fi

# Load only a matching pair, else Traefik would fall back to its own default certificate
tls_pair_matches "$CERT" "$KEY" || die "$KEY is not the key of $CERT (yet?): Traefik keeps the certificate it has"

served() { # SHA-256 fingerprint of Traefik's default certificate (no server name)
    echo | openssl s_client -connect 127.0.0.1:443 -noservername 2>/dev/null \
        | openssl x509 -noout -fingerprint -sha256 2>/dev/null || true
}
wanted=$(openssl x509 -noout -fingerprint -sha256 -in "$CERT")
log "certificate changed ($(openssl x509 -noout -subject -enddate -in "$CERT" | tr '\n' ' ')), reloading Traefik"
touch "$DYNAMIC"
for _ in 1 2 3 4 5 6; do
    sleep 5
    [ "$(served)" != "$wanted" ] || break
done
if [ "$(served)" != "$wanted" ]; then
    warn "Traefik still serves the old certificate after the reload: restarting motuz-traefik"
    systemctl --user restart motuz-traefik.service
fi
echo "$current" > "$STATE"
