#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# First-time deployment on a dedicated Ubuntu/Debian server.
set -euo pipefail
umask 077
die() { echo "BŁĄD: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Uruchom przez sudo."
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
IP= CIDR= SOURCE=
while [[ $# -gt 0 ]]; do
    case "$1" in
        --lan-ip) [[ $# -ge 2 ]] || die "Brak IP."; IP="$2"; shift 2 ;;
        --lan-cidr) [[ $# -ge 2 ]] || die "Brak CIDR."; CIDR="$2"; shift 2 ;;
        --import-db) [[ $# -ge 2 ]] || die "Brak ścieżki bazy."; SOURCE="$2"; shift 2 ;;
        *) die "Użycie: sudo bash deploy/install.sh --lan-ip IP --lan-cidr SIEĆ/24 [--import-db PLIK]" ;;
    esac
done
[[ -n "$IP" && -n "$CIDR" ]] || die "Podaj --lan-ip oraz --lan-cidr."
for cmd in python3 nginx openssl systemctl curl ip runuser; do command -v "$cmd" >/dev/null || die "Brakuje $cmd. Zainstaluj pakiety wg instrukcji."; done
# Refuse to touch an existing installation or database. Updates/restores are separate.
[[ ! -e /opt/printer-license/venv && ! -e /var/lib/printer-license/licenses.sqlite3 && ! -e /etc/printer-license/server.env ]] ||
    die "Wykryto istniejące wdrożenie. Nie nadpisano go; użyj procedury aktualizacji w dokumentacji."
for f in /etc/nginx/conf.d/printer-license-limits.conf /etc/nginx/sites-enabled/printer-license-lan.conf /etc/systemd/system/printer-license.service; do
    [[ ! -e "$f" ]] || die "Wykryto istniejącą konfigurację: $f"
done
python3 - "$IP" "$CIDR" <<'PY'
import ipaddress, json, subprocess, sys
if sys.version_info < (3, 11): raise SystemExit("Wymagany Python 3.11+")
ip = ipaddress.IPv4Address(sys.argv[1])
net = ipaddress.IPv4Network(sys.argv[2], strict=True)
private = [ipaddress.IPv4Network(s) for s in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
if ip not in net or not any(net.subnet_of(n) for n in private): raise SystemExit("Wymagany prywatny LAN i należący do niego IP.")
local = json.loads(subprocess.check_output(["ip","-j","-4","addr","show"]))
if not any(a.get("local") == str(ip) for nic in local for a in nic.get("addr_info", [])): raise SystemExit("IP nie jest przypisany do serwera.")
PY
[[ -z "$SOURCE" || -f "$SOURCE" ]] || die "Nie znaleziono źródłowej bazy."
if [[ -n "$SOURCE" ]]; then SOURCE="$(realpath "$SOURCE")"; fi
getent group www-data >/dev/null || die "Brak grupy nginx www-data."
if ! id printer-license >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/printer-license --shell /usr/sbin/nologin printer-license
fi
# No secrets or database inside the deployment code tree.
install -d -m 0755 /opt/printer-license
install -d -m 0700 -o printer-license -g printer-license /var/lib/printer-license
install -d -m 0700 /etc/printer-license /etc/printer-license/tls /var/lib/printer-license-backups
install -d -m 0755 /usr/local/share/printer-license
(umask 022; python3 -m venv /opt/printer-license/venv)
# Public code is installed, not run from the administrator's personal checkout.
# Use root-owned app files and a separate runtime account. Make wheel/cache files
# readable to the runtime via a conventional venv umask.
(umask 022; /opt/printer-license/venv/bin/python -m pip install "$ROOT[server]")
chmod -R a+rX /opt/printer-license/venv
/opt/printer-license/venv/bin/python -m pip freeze > /opt/printer-license/installed-versions.txt
cd /opt/printer-license
if [[ -n "$SOURCE" ]]; then
    # The old service must have been stopped to avoid two divergent ledgers.
    /opt/printer-license/venv/bin/python -m printer_license.backup snapshot --db "$SOURCE" --output /var/lib/printer-license/licenses.sqlite3
    chown printer-license:printer-license /var/lib/printer-license/licenses.sqlite3
fi
runuser -u printer-license -- /opt/printer-license/venv/bin/python -m printer_license --db /var/lib/printer-license/licenses.sqlite3 init
# LAN uses a private root CA; only the CA certificate is distributed to Windows.
TLS=/etc/printer-license/tls
[[ ! -e "$TLS/lan-ca.key" ]] || die "Wykryto istniejący klucz CA."
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 1825 -subj "/CN=Printer License LAN CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout "$TLS/lan-ca.key" -out "$TLS/lan-ca.crt"
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$IP" -keyout "$TLS/lan-server.key" -out "$TLS/lan-server.csr"
printf '%s\n' "basicConstraints=critical,CA:FALSE" "keyUsage=critical,digitalSignature,keyEncipherment" \
    "extendedKeyUsage=serverAuth" "subjectAltName=IP:$IP" "subjectKeyIdentifier=hash" "authorityKeyIdentifier=keyid,issuer" > "$TLS/lan-extensions.cnf"
openssl x509 -req -in "$TLS/lan-server.csr" -CA "$TLS/lan-ca.crt" -CAkey "$TLS/lan-ca.key" -CAcreateserial \
    -days 365 -sha256 -extfile "$TLS/lan-extensions.cnf" -out "$TLS/lan-server.crt"
openssl verify -CAfile "$TLS/lan-ca.crt" -verify_ip "$IP" "$TLS/lan-server.crt"
install -m 0644 "$TLS/lan-ca.crt" /usr/local/share/printer-license/lan-ca.crt
# Default to sandbox until the operator explicitly switches on live.
printf '%s\n' 'PRINTER_LICENSE_FLAGS=' > /etc/printer-license/server.env
install -m 0755 "$ROOT/deploy/license-admin" /usr/local/sbin/printer-license-admin
install -m 0644 "$ROOT"/deploy/systemd/* /etc/systemd/system/
install -m 0644 "$ROOT/deploy/nginx/printer-license-limits.conf" /etc/nginx/conf.d/
install -m 0644 "$ROOT/deploy/nginx/printer-license-api.conf" /etc/nginx/snippets/
sed -e "s|@IP@|$IP|g" -e "s|@CIDR@|$CIDR|g" "$ROOT/deploy/nginx/lan.conf.template" > /etc/nginx/sites-available/printer-license-lan.conf
ln -s /etc/nginx/sites-available/printer-license-lan.conf /etc/nginx/sites-enabled/printer-license-lan.conf
if ! nginx -t; then
    rm -f /etc/nginx/sites-enabled/printer-license-lan.conf
    die "Błąd konfiguracji nginx. Nie uruchomiono API. Sprawdź instrukcję."
fi
systemctl daemon-reload
systemctl enable --now printer-license.socket printer-license.service printer-license-backup.timer
systemctl enable --now nginx
systemctl reload nginx
# Initial validated backup, then prove HTTP over TLS.
systemctl start printer-license-backup.service
curl --fail --silent --show-error --retry 5 --retry-connrefused --cacert /usr/local/share/printer-license/lan-ca.crt "https://$IP:8443/health"
printf '\nSerwer LAN gotowy: https://%s:8443\n' "$IP"
echo "Publiczny certyfikat CA do skopiowania: /usr/local/share/printer-license/lan-ca.crt"
echo "Nie przekierowuj portu 8443 na routerze. Włącz LIVE dopiero po teście."
