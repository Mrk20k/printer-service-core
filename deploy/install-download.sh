#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Separate public site. Does not migrate, restart or expose the licensing API.
set -euo pipefail
umask 077
die() { echo "BŁĄD: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Uruchom przez sudo."
[[ $# -eq 0 ]] || die "Użycie: sudo bash deploy/install-download.sh"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
BASE=/opt/paperreset-download
CONFIG=/etc/paperreset-download
STATE=/var/lib/paperreset-download
for cmd in python3 nginx systemctl curl; do command -v "$cmd" >/dev/null || die "Brak $cmd."; done
if ! id paperreset-web >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$STATE" --shell /usr/sbin/nologin paperreset-web
fi
install -d -m 0755 "$BASE" "$BASE/download_site" "$BASE/download_site/assets"
install -d -m 0750 -o root -g paperreset-web "$STATE" "$STATE/releases"
install -d -m 0700 "$CONFIG"
if [[ ! -s "$CONFIG/site.env" || ! -s "$CONFIG/turnstile-secret" ]]; then
    printf 'Turnstile Site key (publiczny): '
    read -r SITE_KEY
    printf 'Turnstile Secret key (niewidoczny podczas wklejania): '
    read -rs SECRET_KEY
    echo
    [[ "$SITE_KEY" =~ ^[A-Za-z0-9_-]{10,128}$ && "$SECRET_KEY" =~ ^[A-Za-z0-9_-]{10,256}$ ]] || die "Nieprawidłowe klucze Turnstile."
    printf 'PAPERRESET_SITE_KEY=%s\nPAPERRESET_RELEASE_DIR=%s/current\n' "$SITE_KEY" "$STATE" > "$CONFIG/site.env"
    printf '%s\n' "$SECRET_KEY" > "$CONFIG/turnstile-secret"
    chmod 0600 "$CONFIG/site.env" "$CONFIG/turnstile-secret"
    unset SECRET_KEY SITE_KEY
fi
if [[ ! -x "$BASE/venv/bin/python" ]]; then
    (umask 022; python3 -m venv "$BASE/venv")
fi
(umask 022; "$BASE/venv/bin/python" -m pip install 'fastapi>=0.115,<1' 'uvicorn>=0.30,<1')
chmod -R a+rX "$BASE/venv"
install -m 0644 "$ROOT"/download_site/*.py "$BASE/download_site/"
install -m 0644 "$ROOT"/download_site/assets/* "$BASE/download_site/assets/"
install -m 0644 "$ROOT/deploy/download/paperreset-download.service" /etc/systemd/system/
NGINX_SITE=/etc/nginx/conf.d/paperreset-download.conf
BACKUP="$(mktemp "$CONFIG/nginx-old.XXXXXX")"
if [[ -f "$NGINX_SITE" ]]; then cp "$NGINX_SITE" "$BACKUP"; else rm -f "$BACKUP"; fi
install -m 0644 "$ROOT/deploy/download/nginx.conf" "$NGINX_SITE"
if ! nginx -t; then
    if [[ -f "$BACKUP" ]]; then install -m 0644 "$BACKUP" "$NGINX_SITE"; else rm -f "$NGINX_SITE"; fi
    rm -f "$BACKUP"
    die "Konfiguracja nginx nie przeszła testu; przywrócono poprzedni plik."
fi
rm -f "$BACKUP"
systemctl daemon-reload
systemctl enable paperreset-download.service
systemctl restart paperreset-download.service
systemctl reload nginx
curl --fail --silent --show-error --retry 5 --retry-connrefused -H 'Host: papersreset.pl' http://127.0.0.1:9080/ >/dev/null
echo 'Strona gotowa lokalnie: http://127.0.0.1:9080 (Host: papersreset.pl).'
echo 'Dodaj w istniejącym Cloudflare Tunnel trasę papersreset.pl → http://127.0.0.1:9080.'
echo 'Nie przekierowuj portów routera; API i panel administratora pozostają odrębne.'
