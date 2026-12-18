#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Install the private panel independently of the already deployed API.
set -euo pipefail
umask 077
die() { echo "BŁĄD: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Uruchom przez sudo."
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
BASE=/opt/printer-license
DB=/var/lib/printer-license/licenses.sqlite3
AUTH=/etc/printer-license/admin.json
VENV="$BASE/admin-venv"
[[ $# -eq 0 ]] || die "Użycie: sudo bash deploy/install-admin.sh"
[[ -s "$DB" && -x "$BASE/venv/bin/python" && -f /etc/printer-license/server.env ]] ||
    die "Najpierw zainstaluj serwer licencji (deploy/install.sh)."
id printer-license >/dev/null 2>&1 || die "Brak użytkownika usługi."
for cmd in python3 systemctl curl runuser; do command -v "$cmd" >/dev/null || die "Brak $cmd."; done
# Refuse incompatible DB; never initialize or migrate a production DB implicitly.
runuser -u printer-license -- "$BASE/venv/bin/python" - "$DB" <<'PY'
import sqlite3,sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+"?mode=ro",uri=True) as db:
    if db.execute("PRAGMA user_version").fetchone()[0] != 3:
        raise SystemExit("Wymagana istniejąca baza licencji w schemacie 3.")
PY
# Online backup uses the established production procedure.
systemctl start printer-license-backup.service
if [[ -f /etc/systemd/system/printer-license-admin.service ]]; then
    systemctl stop printer-license-admin.service
fi
if [[ ! -x "$VENV/bin/python" ]]; then
    (umask 022; python3 -m venv "$VENV")
fi
(umask 022; "$VENV/bin/python" -m pip install --upgrade "$ROOT[server]")
chmod -R a+rX "$VENV"
if [[ ! -f "$AUTH" ]]; then
    "$VENV/bin/python" -m printer_license.admin set-password --auth-file "$AUTH"
fi
chmod 0600 "$AUTH"
chown root:root "$AUTH"
install -m 0644 "$ROOT/deploy/printer-license-admin.service" /etc/systemd/system/printer-license-admin.service
systemctl daemon-reload
systemctl enable --now printer-license-admin.service
curl --fail --silent --show-error --retry 5 --retry-connrefused --output /dev/null http://127.0.0.1:8765/login
printf '\nPanel administratora: http://127.0.0.1:8765\n'
echo "Otwórz w przeglądarce na Ubuntu. API i jego konfiguracja pozostały bez zmian."
echo "Panel nie nasłuchuje w sieci LAN ani w internecie. Nie dodawaj go do nginx."
