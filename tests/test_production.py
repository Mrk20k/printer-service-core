# SPDX-License-Identifier: AGPL-3.0-or-later
"""Production guardrails tested locally, without systemd or a physical printer."""
import dataclasses
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from printer_core.models import PrinterIdentity, ServiceError
from printer_license.__main__ import main, validate_systemd_socket
from printer_license.backup import snapshot, daily, verify
from printer_license.common import ApiError
from printer_license.service import LicenseService


class ProductionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "licenses.sqlite3"
        self.now = 100000
        self.svc = LicenseService(self.db, clock=lambda: self.now, hourly_prepare_limit=2)
        self.license = self.svc.issue_key("sandbox", 5)

    def plan(self, request_id):
        return {"request_id": request_id, "mode": "sandbox",
                "device": dataclasses.asdict(PrinterIdentity("L3160", "SIMULATED-0001", firmware="SIM"))}

    def test_limit_counts_new_plans_not_retries_and_not_credits(self):
        key = self.license["key"]
        first = self.plan(uuid4().hex)
        result = self.svc.prepare(key, first)
        self.assertEqual(self.svc.prepare(key, first), result)
        self.svc.prepare(key, self.plan(uuid4().hex))
        with self.assertRaises(ApiError) as err:
            self.svc.prepare(key, self.plan(uuid4().hex))
        self.assertEqual(err.exception.status, 429)
        self.assertEqual(self.svc.balance(key)["credits_remaining"], 5)
        self.now += 3601
        self.svc.prepare(key, self.plan(uuid4().hex))
        self.assertEqual(self.svc.balance(key)["reserved_credits"], 0)

    def test_backup_copies_existing_ledger_without_overwriting(self):
        self.svc.topup(self.license["license_id"], 2)
        dest = snapshot(self.db, self.root / "copy.sqlite3")
        self.assertEqual(verify(dest), 4)
        self.assertEqual(LicenseService(dest).balance(self.license["key"])["credits_remaining"], 7)
        self.svc.topup(self.license["license_id"], 1)
        with self.assertRaises(ServiceError):
            snapshot(self.db, dest)
        self.assertEqual(LicenseService(dest).balance(self.license["key"])["credits_remaining"], 7)
        self.assertEqual(self.svc.balance(self.license["key"])["credits_remaining"], 8)

    def test_invalid_backup_not_published(self):
        corrupt = self.root / "corrupt.sqlite3"
        corrupt.write_bytes(b"not sqlite")
        dest = self.root / "bad-backup.sqlite3"
        with self.assertRaises((ServiceError, sqlite3.Error)):
            snapshot(corrupt, dest)
        self.assertFalse(dest.exists())

    def test_daily_copy_and_prune_only_named_old_files(self):
        backups = self.root / "backups"
        backups.mkdir()
        old = backups / "licenses-20000101T000000000000Z.sqlite3"
        old.write_bytes(b"old")
        other = backups / "manual.sqlite3"
        other.write_bytes(b"manual")
        new = daily(self.db, backups)
        self.assertTrue(new.is_file())
        self.assertFalse(old.exists())
        self.assertTrue(other.exists())
        self.assertEqual(verify(new), 4)

    def test_health_detects_missing_db_without_creating_empty_one(self):
        self.assertTrue(self.svc.healthy())
        self.db.unlink()
        self.assertFalse(self.svc.healthy())
        self.assertFalse(self.db.exists())

    def test_production_missing_db_does_not_create_new_ledger(self):
        missing = self.root / "missing.sqlite3"
        with patch("printer_license.__main__.validate_systemd_socket"):
            self.assertEqual(main(["--db", str(missing), "serve", "--systemd-socket"]), 1)
        self.assertFalse(missing.exists())

    def test_insecure_live_is_rejected(self):
        self.assertEqual(main(["--db", str(self.db), "serve", "--insecure-sandbox", "--enable-live"]), 1)


@unittest.skipUnless(os.name == "posix" and hasattr(socket, "AF_UNIX"), "Unix socket required")
class SocketGuardTests(unittest.TestCase):
    def test_private_socket_only(self):
        try:
            sock = socket.socket(socket.AF_UNIX)
        except OSError:
            self.skipTest("AF_UNIX unavailable in this execution environment")
        with tempfile.TemporaryDirectory() as d, sock:
            path = str(Path(d) / "api.sock")
            sock.bind(path)
            sock.listen()
            os.chmod(path, 0o660)
            with patch.dict(os.environ, {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "1"}):
                validate_systemd_socket(path, sock.fileno())
                os.chmod(path, 0o666)
                with self.assertRaises(ServiceError):
                    validate_systemd_socket(path, sock.fileno())
                with socket.socket(socket.AF_INET) as tcp:
                    tcp.bind(("127.0.0.1", 0))
                    tcp.listen()
                    with self.assertRaises(ServiceError):
                        validate_systemd_socket(path, tcp.fileno())

    def test_mocked_socket_permission_and_family_guard(self):
        path = "/run/printer-license.sock"
        listener = MagicMock()
        listener.__enter__.return_value = listener
        listener.family = socket.AF_UNIX
        listener.type = socket.SOCK_STREAM
        listener.getsockopt.return_value = 1
        listener.getsockname.return_value = path
        with patch.dict(os.environ, {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "1"}), \
                patch("printer_license.__main__.socket.socket", return_value=listener), \
                patch("printer_license.__main__.os.dup", return_value=4), \
                patch("printer_license.__main__.os.stat") as info:
            info.return_value.st_mode = 0o660
            validate_systemd_socket()
            info.return_value.st_mode = 0o666
            with self.assertRaises(ServiceError):
                validate_systemd_socket()
            info.return_value.st_mode = 0o660
            listener.family = socket.AF_INET
            with self.assertRaises(ServiceError):
                validate_systemd_socket()

    def test_no_systemd_activation_is_rejected(self):
        with patch.dict(os.environ, {"LISTEN_PID": "0", "LISTEN_FDS": "1"}):
            with self.assertRaises(ServiceError):
                validate_systemd_socket()
