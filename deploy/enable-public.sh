#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run only AFTER own DNS points to this host and public port 80/443 is reachable.
set -euo pipefail
umask 022
[[ $EUID -eq 0 ]] || { echo "Uruchom przez sudo." >&2; exit 1; }
[[ $# -eq 2 ]] || { echo "Użycie: sudo bash deploy/enable-public.sh DOMENA EMAIL" >&2; exit 2; }
DOMAIN="$1"
EMAIL="$2"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
python3 - "$DOMAIN" <<'PY'
import re,sys
d=sys.argv[1]
if not (1<len(d)<=253 and "." in d and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", l) for l in d.split("."))):
    raise SystemExit("Podaj prawidłową domenę ASCII małymi literami.")
PY
[[ -s /etc/nginx/snippets/printer-license-api.conf && -e /etc/systemd/system/printer-license.service ]] || { echo "Najpierw zainstaluj serwer LAN." >&2; exit 1; }
command -v certbot >/dev/null || { echo "Zainstaluj certbot." >&2; exit 1; }
install -d -m 0755 /var/www/printer-license-acme
# HTTP contains only the ACME challenge; it never exposes the license API.
challenge="/etc/nginx/sites-available/printer-license-acme-$DOMAIN.conf"
public="/etc/nginx/sites-available/printer-license-public-$DOMAIN.conf"
sed "s|@DOMAIN@|$DOMAIN|g" "$ROOT/deploy/nginx/acme.conf.template" > "$challenge"
ln -sfn "$challenge" "/etc/nginx/sites-enabled/${challenge##*/}"
nginx -t
systemctl reload nginx
certbot certonly --webroot -w /var/www/printer-license-acme --cert-name "$DOMAIN" \
    -d "$DOMAIN" --email "$EMAIL" --agree-tos --non-interactive --keep-until-expiring
sed "s|@DOMAIN@|$DOMAIN|g" "$ROOT/deploy/nginx/public.conf.template" > "$public"
ln -sfn "$public" "/etc/nginx/sites-enabled/${public##*/}"
if ! nginx -t; then rm -f "/etc/nginx/sites-enabled/${public##*/}"; exit 1; fi
install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
printf '%s\n' '#!/bin/sh' 'nginx -t && systemctl reload nginx' > /etc/letsencrypt/renewal-hooks/deploy/printer-license-nginx
chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/printer-license-nginx
systemctl reload nginx
systemctl enable --now certbot.timer
curl --fail --silent --show-error "https://$DOMAIN/health"
printf '\nPubliczny adres aplikacji: https://%s\n' "$DOMAIN"
