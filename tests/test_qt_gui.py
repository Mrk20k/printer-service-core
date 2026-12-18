# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qt offscreen UI tests; optional GUI dependencies required."""
import os
from dataclasses import replace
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
        # No test is allowed to enumerate this runner's actual network or USB.
        usb_patch = patch("printer_license.gui.discover_usb", return_value=[])
        wifi_patch = patch("printer_license.gui.discover_wifi", return_value=[])
        self.usb = usb_patch.start()
        self.wifi = wifi_patch.start()
        self.addCleanup(wifi_patch.stop)
        self.addCleanup(usb_patch.stop)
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
        if self.window.printers.currentIndex() == 0 and self.window.printers.count() > 1:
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
                         ["Automatyczne (USB / Wi-Fi)", "USB", "Wi-Fi"])
        dev = Device("snmp", self.printer.identity, "192.168.9.2")
        with patch("printer_license.gui.discover_wifi", return_value=[dev]):
            self.select("snmp")
        self.assertTrue(self.window.reset.isEnabled())
        with patch.object(self.window, "ask", return_value=False) as warning:
            self.window.reset.click()
            warning.assert_called_once()
            self.assertIn("absorber", warning.call_args.args[1].lower())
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

    def test_automatic_scan_selects_single_and_requests_server_profile_without_write(self):
        dev = Device("snmp", self.printer.identity, "192.168.9.2")
        self.wifi.return_value = [dev]
        with patch.object(self.service, "prepare", wraps=self.service.prepare) as prepare:
            self.load(self.live)
            prepare.assert_called_once()
            self.assertEqual(prepare.call_args.args[1]["device"]["model"], self.printer.identity.model)
        self.usb.assert_called_once()
        self.wifi.assert_called_once()
        self.assertEqual(self.window.mode.currentData(), "auto")
        self.assertEqual(self.window.selection(), dev)
        self.assertTrue(self.window.reset.isEnabled())
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.balance(self.live), 2)

    def test_diagnostic_key_auto_checks_and_never_resets(self):
        key=self.service.issue_key("diagnostic",0)
        self.wifi.return_value=[Device("snmp",self.printer.identity,"192.168.9.2")]
        before=dict(self.printer.memory)
        with patch.object(self.service,"authorize",side_effect=AssertionError("unexpected authorise")):
            self.load(key)
            self.assertIn("Tryb diagnostyczny",self.window.balance.text())
            self.assertIn("Nie zmieniono pamięci",self.window.status.text())
            self.assertEqual(self.window.reset.text(),"Sprawdź ponownie")
            self.assertTrue(self.window.reset.isEnabled())
            self.window.reset.click()
            self.wait()
            self.assertIn("Nie zmieniono pamięci",self.window.status.text())
        self.assertEqual(self.printer.write_count,0)
        self.assertEqual(self.printer.memory,before)
        self.assertEqual(self.service.balance(key["key"])["spent_credits"],0)

    def test_diagnostic_no_device_is_reported_but_live_is_not(self):
        import json
        self.load(self.live)
        with self.service._tx() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM diagnostic_failures").fetchone()[0],0)
        code=self.service.issue_key("diagnostic",0)
        self.load(code)
        self.assertIn("Raport diagnostyczny zapisano",self.window.status.text())
        self.assertFalse(self.window.reset.isEnabled())
        with self.service._tx() as db:
            rows=db.execute("SELECT license_id,payload FROM diagnostic_failures").fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["license_id"],code["license_id"])
        self.assertEqual(json.loads(rows[0]["payload"])["reason"],"no_device")
        self.assertEqual(self.printer.write_count,0)

    def test_usbprint_open_but_identity_unconfirmed(self):
        import json
        code=self.service.issue_key("diagnostic",0)
        def partially_detected(*, trace=None):
            trace.usbprint("channel_open","ok",pid="0885",mi="01")
            trace.usbprint("identify","ok",pid="0885",mi="01")
            trace.usbprint("status","error",pid="0885",mi="01")
            return []
        self.usb.side_effect=partially_detected
        self.load(code)
        self.assertIn("otwarto kanał serwisowy USB",self.window.status.text())
        self.assertIn("Nie udało się potwierdzić",self.window.status.text())
        self.assertFalse(self.window.reset.isEnabled())
        with self.service._tx() as db:
            row,=db.execute("SELECT payload FROM diagnostic_failures").fetchall()
            self.assertEqual(json.loads(row[0])["reason"],"usbprint_probe")
        self.assertEqual(self.printer.write_count,0)

    def test_missing_printer_can_refresh_without_reentering_key(self):
        with patch.object(self.service, "prepare", wraps=self.service.prepare) as prepare:
            self.load(self.live)
            self.assertFalse(self.window.reset.isEnabled())
            self.assertIn("Nie znaleziono drukarki", self.window.status.text())
            self.assertIn("USB", self.window.status.text())
            self.assertIn("tej samej sieci Wi-Fi", self.window.status.text())
            self.assertTrue(self.window.refresh.isEnabled())
            prepare.assert_not_called()
        self.usb.return_value = [Device("usb", self.printer.identity, usb_index=0)]
        self.window.refresh.click(); self.wait()
        self.assertTrue(self.window.reset.isEnabled())
        self.assertEqual(self.balance(self.live), 2)
        self.assertEqual(self.printer.write_count, 0)

    def test_multiple_distinct_printers_require_choice(self):
        self.usb.return_value = [Device("usb", self.printer.identity, usb_index=0)]
        self.wifi.return_value = [Device("snmp", replace(self.printer.identity, serial="OTHER"), "192.168.9.3")]
        with patch.object(self.service, "prepare", wraps=self.service.prepare) as prepare:
            self.load(self.live)
            self.assertIsNone(self.window.selection())
            self.assertFalse(self.window.reset.isEnabled())
            prepare.assert_not_called()
            self.window.printers.setCurrentIndex(1); self.wait()
            prepare.assert_called_once()
            self.assertTrue(self.window.reset.isEnabled())
        self.assertEqual(self.balance(self.live), 2)

    def test_same_device_on_both_connections_prefers_usb(self):
        usb = Device("usb", self.printer.identity, usb_index=0)
        self.usb.return_value = [usb]
        self.wifi.return_value = [Device("snmp", self.printer.identity, "192.168.9.2")]
        self.load(self.live)
        self.assertEqual(self.window.selection(), usb)
        self.assertEqual(self.window.printers.count(), 3)
        self.assertTrue(self.window.reset.isEnabled())
        self.assertEqual(self.printer.write_count, 0)

    def test_unsupported_model_identified_and_rejected_by_server(self):
        self.printer.identity = replace(self.printer.identity, model="L3250 Series")
        self.wifi.return_value = [Device("snmp", self.printer.identity, "192.168.9.2")]
        with patch.object(self.service, "prepare", wraps=self.service.prepare) as prepare:
            self.load(self.live)
            prepare.assert_called_once()
            self.assertEqual(prepare.call_args.args[1]["device"]["model"], "L3250 Series")
        self.assertIn("L3250", self.window.status.text())
        self.assertIn("nie ma zweryfikowanego profilu", self.window.status.text())
        self.assertFalse(self.window.reset.isEnabled())
        self.assertEqual(self.balance(self.live), 2)
        self.assertEqual(self.printer.write_count, 0)

    def test_sandbox_auto_selects_simulator_and_never_scans_hardware(self):
        self.load(self.sandbox)
        self.assertEqual(self.window.mode.currentData(), "sim")
        self.assertTrue(self.window.reset.isEnabled())
        self.usb.assert_not_called(); self.wifi.assert_not_called()
        self.assertEqual(self.balance(self.sandbox), 3)
        self.assertEqual(self.sim.write_count, 0)

    def test_invalid_key_does_not_start_discovery(self):
        self.window.key.setText("PSC-L-" + "x"*43)
        self.window.load_button.click(); self.wait()
        self.usb.assert_not_called(); self.wifi.assert_not_called()
        self.assertFalse(self.window.reset.isEnabled())
