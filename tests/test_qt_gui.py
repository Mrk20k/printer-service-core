# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qt offscreen UI tests; optional GUI dependencies required."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication
    from printer_license.gui import Window
except ImportError:
    QApplication = None

from printer_core.models import PrinterIdentity
from printer_core.transports import Simulator
from printer_license.common import SandboxProfiles
from printer_license.desktop import DesktopController
from printer_license.discovery import Device
from printer_license.pending import PendingStore
from printer_license.service import LicenseService
from test_desktop import MockPrinter
from test_license import DirectApi


@unittest.skipIf(QApplication is None, "Install the gui extra to run Qt tests")
class QtWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.service = LicenseService(self.path / "state.sqlite3", allow_live=True)
        self.live = self.service.issue_key("live", 2)
        self.sandbox = self.service.issue_key("sandbox", 3)
        self.sim = Simulator("L3160", SandboxProfiles(), lab_mode=True)
        self.printer = MockPrinter()
        self.controller = DesktopController(
            self.path / "journals",
            api_factory=lambda server, key, **kw: DirectApi(self.service, key),
            transport_factory=lambda s: self.sim if s.transport == "sim" else self.printer)
        self.store = PendingStore(self.path / "journals")
        self.window = Window(self.controller, self.store, "https://example.invalid", sandbox=True)
        self.window.show()
        self.addCleanup(self.close)

    def close(self):
        self.wait()
        self.window.close()
        self.app.processEvents()

    def wait(self):
        deadline = time.monotonic() + 5
        while self.window.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.app.processEvents()
        self.assertFalse(self.window.busy, "UI task timed out")

    def load(self, key):
        self.window.key.setText(key["key"])
        self.assertFalse(self.window.reset.isEnabled())
        self.window.load_button.click()
        self.wait()

    def select(self, mode):
        self.window.mode.setCurrentIndex(self.window.mode.findData(mode))
        self.wait()
        self.assertFalse(self.window.reset.isEnabled())
        self.window.printers.setCurrentIndex(1)
        self.wait()

    def balance(self, key):
        return self.service.balance(key["key"])["credits_remaining"]

    def test_sandbox_full_workflow_and_cancel(self):
        self.load(self.sandbox)
        self.assertEqual(self.window.remaining, 3)
        self.select("sim")
        self.assertTrue(self.window.reset.isEnabled())
        with patch.object(self.window, "ask", return_value=False):
            self.window.reset.click()
        self.assertEqual(self.sim.write_count, 0)
        self.assertEqual(self.balance(self.sandbox), 3)
        with patch.object(self.window, "ask", return_value=True):
            self.window.reset.click()
            self.wait()
        self.assertEqual(self.window.remaining, 2)
        self.assertFalse(self.window.reset.isEnabled())
        self.assertIsNone(self.store.load(self.sandbox["license_id"]))

    def test_real_selection_cancel_and_restart(self):
        self.load(self.live)
        self.assertEqual([self.window.mode.itemText(i) for i in range(1, self.window.mode.count())],
                         ["USB", "Wi-Fi"])
        dev = Device("snmp", self.printer.identity, "192.168.9.2")
        with patch("printer_license.gui.discover_wifi", return_value=[dev]):
            self.select("snmp")
        self.assertTrue(self.window.reset.isEnabled())
        with patch.object(self.window, "ask", return_value=False) as warning:
            self.window.reset.click()
            warning.assert_called_once()
            self.assertIn("fizycznie wymieniony", warning.call_args.args[1])
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.balance(self.live), 2)
        with patch.object(self.window, "ask", return_value=True), patch("printer_license.gui.QMessageBox.information"):
            self.window.reset.click()
            self.wait()
            self.assertEqual(self.window.reset.text(), "Sprawdź po restarcie")
            self.assertTrue(self.window.reset.isEnabled())
            self.assertIsNotNone(self.store.load(self.live["license_id"]))
            self.assertEqual(self.service.balance(self.live["key"])["spent_credits"], 0)
            self.window.reset.click()
            self.wait()
        self.assertIsNone(self.store.load(self.live["license_id"]))
        self.assertEqual(self.service.balance(self.live["key"])["spent_credits"], 1)
        self.assertFalse(self.window.reset.isEnabled())

    def test_pending_restart_recovered_after_reopen(self):
        self.load(self.live)
        dev = Device("snmp", self.printer.identity, "192.168.9.2")
        with patch("printer_license.gui.discover_wifi", return_value=[dev]):
            self.select("snmp")
        with patch.object(self.window, "ask", return_value=True), patch("printer_license.gui.QMessageBox.information"):
            self.window.reset.click()
            self.wait()
        writes = self.printer.write_count
        self.window.close()
        self.window = Window(self.controller, self.store, "https://example.invalid", sandbox=True)
        self.window.show()
        self.load(self.live)
        self.assertIsNotNone(self.window.pending)
        with patch("printer_license.gui.discover_wifi", return_value=[dev]):
            self.select("snmp")
        with patch.object(self.window, "ask", return_value=True):
            self.window.reset.click()
            self.wait()
        self.assertEqual(self.printer.write_count, writes)
        self.assertEqual(self.service.balance(self.live["key"])["spent_credits"], 1)
        self.assertIsNone(self.store.load(self.live["license_id"]))

    def test_usb_list_and_unavailable_printer(self):
        self.load(self.live)
        wrong = Device("usb", PrinterIdentity("L3160", "WRONG-SERIAL"), usb_index=0)
        with patch("printer_license.gui.discover_usb", return_value=[wrong]):
            self.select("usb")
        self.assertFalse(self.window.reset.isEnabled())
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.balance(self.live), 2)

    def test_key_change_disables_reset(self):
        self.load(self.sandbox)
        self.select("sim")
        self.assertTrue(self.window.reset.isEnabled())
        self.window.key.setText("invalid")
        self.assertFalse(self.window.reset.isEnabled())
        self.assertIsNone(self.window.remaining)
        self.assertFalse(self.window.mode.isEnabled())
