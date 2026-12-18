#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Activate one immutable test artifact. The website never serves arbitrary paths.
set -euo pipefail
umask 077
die() { echo "BŁĄD: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "Uruchom przez sudo."
[[ $# -eq 1 ]] || die "Użycie: sudo bash deploy/publish-download.sh /ścieżka/do/wypakowanego-artefaktu"
[[ -d "$1" ]] || die "Nie znaleziono katalogu artefaktu."
SOURCE="$(realpath "$1")"
BASE=/opt/paperreset-download
STATE=/var/lib/paperreset-download
[[ -d "$STATE/releases" && -x "$BASE/venv/bin/python" ]] || die "Najpierw uruchom install-download.sh."
cd "$BASE"
# Validate and copy through a temporary same-filesystem directory, validate again
# after copying. Root-controlled immutable files; never serve from the upload dir.
NEW="$(mktemp -d "$STATE/releases/.stage.XXXXXX")"
trap 'rm -rf -- "$NEW"' EXIT
RELEASE="$("$BASE/venv/bin/python" - "$SOURCE" "$NEW" <<'PY'
from pathlib import Path
import shutil,sys
from download_site.release import load_release
old=load_release(Path(sys.argv[1]))
new=Path(sys.argv[2])
shutil.copyfile(old.path,new/old.file)
shutil.copyfile(old.path.parent/"release.json",new/"release.json")
verified=load_release(new)
print(f"{verified.version}-{verified.sha256[:16]}")
PY
)"
TARGET="$STATE/releases/$RELEASE"
[[ ! -e "$TARGET" ]] || die "Ta wersja pliku już istnieje."
chown root:paperreset-web "$NEW" "$NEW/"*
chmod 0750 "$NEW"
chmod 0640 "$NEW/"*
mv -- "$NEW" "$TARGET"
OLD="$(readlink "$STATE/current" 2>/dev/null || true)"
ln -s "$TARGET" "$STATE/.current-new-$$"
mv -Tf -- "$STATE/.current-new-$$" "$STATE/current"
if ! systemctl restart paperreset-download.service ||
   ! curl --fail --silent --show-error --retry 5 --retry-connrefused -H 'Host: papersreset.pl' http://127.0.0.1:9080/ | grep -q 'Pobierz instalator'; then
    if [[ -n "$OLD" ]]; then
        ln -s "$OLD" "$STATE/.current-rollback-$$"
        mv -Tf -- "$STATE/.current-rollback-$$" "$STATE/current"
    else
        rm -f "$STATE/current"
    fi
    systemctl restart paperreset-download.service || true
    die "Publikacja nie powiodła się; przywrócono poprzedni wskaźnik wersji."
fi
echo "Opublikowano testowy instalator: $RELEASE"
echo "Pobieranie przez https://papersreset.pl po CAPTCHA (jeśli trasa Cloudflare jest aktywna)."
