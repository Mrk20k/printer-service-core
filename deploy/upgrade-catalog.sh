#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Coordinated schema-2/3/4 -> schema-5 deployment for an existing API and local panel.
set -euo pipefail
umask 077
die() { echo "BŁĄD: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Uruchom przez sudo."
[[ $# -eq 0 ]] || die "Użycie: sudo bash deploy/upgrade-catalog.sh"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
BASE=/opt/printer-license
DB=/var/lib/printer-license/licenses.sqlite3
PY="$BASE/venv/bin/python"
[[ -s "$DB" && -x "$PY" && -f /etc/printer-license/server.env ]] ||
    die "Brak zainstalowanego serwera i istniejącej bazy."
[[ -f /etc/printer-license/admin.json && -f /etc/systemd/system/printer-license-admin.service ]] ||
    die "Brak zainstalowanego lokalnego panelu administratora."
check_db() {
    "$PY" - "$DB" <<'PY'
import sqlite3,sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+"?mode=ro",uri=True) as db:
    if db.execute("PRAGMA user_version").fetchone()[0] not in (2,3,4,5):
        raise SystemExit("Wymagana istniejąca baza w schemacie 2, 3, 4 lub 5.")
    if db.execute("SELECT COUNT(*) FROM reservations WHERE state='held'").fetchone()[0]:
        raise SystemExit("Są nierozliczone operacje. Najpierw potwierdź lub rozpatrz je w panelu.")
PY
}
check_db
echo "Zatrzymywanie API i panelu na czas migracji..."
systemctl stop printer-license.socket printer-license.service printer-license-admin.service printer-license-backup.timer
# Recheck after disabling the socket; no request may start a reset mid-upgrade.
if ! check_db; then
    systemctl start printer-license.socket printer-license.service printer-license-admin.service printer-license-backup.timer
    die "Aktualizacja przerwana; przywrócono dotychczasowe usługi."
fi
trap 'echo "Aktualizacja nie została ukończona. Nie nadpisuj bazy ani nie cofaj wersji w ciemno. Sprawdź ostatni błąd; kopia sprzed migracji znajduje się w /var/lib/printer-license-backups, jeśli etap kopii się udał." >&2' ERR
BACKUP="/var/lib/printer-license-backups/pre-catalog-$(date -u +%Y%m%dT%H%M%S%N).sqlite3"
"$PY" -m printer_license.backup snapshot --db "$DB" --output "$BACKUP"
echo "Kopia sprzed migracji: $BACKUP"
(umask 022; "$PY" -m pip install --upgrade "$ROOT[server]")
chmod -R a+rX "$BASE/venv"
cd "$BASE"
runuser -u printer-license -- "$PY" -m printer_license --db "$DB" init
"$PY" -m printer_license.backup verify "$DB"
"$PY" -m pip freeze > "$BASE/installed-versions.txt"
# API and admin must both use the new DB schema; the existing admin password,
# public route, tunnel, certificate, nginx and live flag are untouched.
bash "$ROOT/deploy/install-admin.sh"
systemctl start printer-license.socket printer-license.service printer-license-backup.timer
curl --fail --silent --show-error --retry 5 --retry-connrefused --unix-socket /run/printer-license.sock http://localhost/health
printf '\nKatalog gotowy. Otwórz http://127.0.0.1:8765/printers na Ubuntu.\n'
