# SPDX-License-Identifier: AGPL-3.0-or-later
"""Consistent, verified online SQLite snapshots; never overwrite a database."""
from argparse import ArgumentParser
import contextlib
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from printer_core.models import ServiceError
from .catalog import SCHEMA_VERSION


def readonly(path):
    path = Path(path).resolve(strict=True)
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)


def verify(path):
    with contextlib.closing(readonly(path)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ServiceError("Kopia bazy jest uszkodzona.")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ServiceError("Kopia ma naruszoną spójność kluczy obcych.")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (1, 2, 3, 4, SCHEMA_VERSION):
            raise ServiceError("Plik nie jest obsługiwaną bazą Printer License.")
        db.execute("SELECT id, credits FROM licenses LIMIT 1").fetchone()
        if version >= 3:
            for table in ('printer_models','printer_pilots','printer_verifications'):
                db.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
        if version >= 4:
            db.execute('SELECT diagnostic FROM licenses LIMIT 1').fetchone()
        if version >= 5:
            db.execute("SELECT id,payload FROM diagnostic_failures LIMIT 1").fetchone()
        return version


def snapshot(source, destination):
    """SQLite's backup API includes committed changes even during concurrent writes."""
    src = Path(source).resolve(strict=True)
    dest = Path(destination).absolute()
    if src == dest.resolve() or dest.exists():
        raise ServiceError("Plik docelowy już istnieje. Nie nadpisano żadnej bazy.")
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".snapshot-", dir=dest.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        deadline = time.monotonic() + 120
        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise ServiceError("Przekroczono czas wykonywania kopii.")
        with contextlib.closing(readonly(src)) as original, contextlib.closing(sqlite3.connect(tmp)) as copy:
            original.backup(copy, pages=128, progress=progress, sleep=0.1)
        verify(tmp)
        with tmp.open("rb") as f:
            os.fsync(f.fileno())
        # Publish only a verified file, atomically and without replacing an old file.
        os.link(tmp, dest)
        if os.name == "posix":
            directory = os.open(dest.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return dest
    finally:
        tmp.unlink(missing_ok=True)


def daily(source, directory, keep_days=30):
    if not 1 <= keep_days <= 365:
        raise ValueError("Retencja kopii: 1–365 dni.")
    now = datetime.now(timezone.utc)
    directory = Path(directory)
    dest = snapshot(source, directory / f"licenses-{now:%Y%m%dT%H%M%S%fZ}.sqlite3")
    # Prune only our own successfully named snapshots, after a new verified backup.
    for path in directory.glob("licenses-*.sqlite3"):
        try:
            age = now - datetime.strptime(path.name, "licenses-%Y%m%dT%H%M%S%fZ.sqlite3").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if age.days >= keep_days and path != dest:
            path.unlink()
    return dest


def main(argv=None):
    p = ArgumentParser(description="Zweryfikowana kopia bazy licencji")
    sub = p.add_subparsers(dest="action", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--db", required=True)
    s.add_argument("--output", required=True)
    d = sub.add_parser("daily")
    d.add_argument("--db", required=True)
    d.add_argument("--directory", required=True)
    d.add_argument("--keep-days", type=int, default=30)
    v = sub.add_parser("verify")
    v.add_argument("file")
    a = p.parse_args(argv)
    try:
        if a.action == "verify":
            print(f"OK: schemat {verify(a.file)}")
        elif a.action == "snapshot":
            print(snapshot(a.db, a.output))
        else:
            print(daily(a.db, a.directory, a.keep_days))
        return 0
    except (OSError, sqlite3.Error, ServiceError, ValueError) as exc:
        p.exit(1, f"BŁĄD: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
