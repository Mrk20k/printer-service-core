# SPDX-License-Identifier: AGPL-3.0-or-later
import tempfile
import unittest

from printer_license.pending import Pending, PendingStore


class PendingTests(unittest.TestCase):
    def test_roundtrip_and_clear(self):
        with tempfile.TemporaryDirectory() as path:
            store = PendingStore(path)
            license_id = "1" * 32
            marker = Pending("2" * 32, "usb", "TEST-DEVICE")
            self.assertIsNone(store.load(license_id))
            store.save(license_id, marker)
            self.assertEqual(PendingStore(path).load(license_id), marker)
            with self.assertRaises(FileExistsError):
                store.save(license_id, Pending("3" * 32, "usb", "OTHER"))
            self.assertEqual(store.load(license_id), marker)
            self.assertIsNone(store.load("3" * 32))
            store.clear(license_id)
            self.assertIsNone(store.load(license_id))
