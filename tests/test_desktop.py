# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless tests of the exact workflow used by the desktop client."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from printer_core.models import PrinterIdentity, ServiceError
from printer_core.profiles import TomlProfiles
from printer_core.transports import Simulator
from printer_core.status import HEADER
from printer_license.common import SandboxProfiles
from printer_license.desktop import DesktopController, Settings
from printer_license.service import LicenseService
from test_license import DirectApi


class MockPrinter(Simulator):
    simulated = False

    def __init__(self):
        super().__init__("L3160", TomlProfiles(), seed=37)
        self.identity = PrinterIdentity("L3160 Series", "54455354303030303031", firmware=None)

    def exchange(self, frame):
        if frame[:2] == b"st":
            serial = b"TEST000001"
            payload = bytes((1, 1, 4, 0x40, len(serial))) + serial
            return HEADER + len(payload).to_bytes(2, "little") + payload
        return super().exchange(frame)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.server = LicenseService(self.path / "state.sqlite3", allow_live=True)
        self.settings = Settings("https://example.invalid", self.server.issue_key("sandbox", 3)["key"])
        self.live = replace(self.settings, key=self.server.issue_key("live", 3)["key"],
                            transport="snmp", ip="192.168.10.2")
        self.sim = Simulator("L3160", SandboxProfiles(), lab_mode=True)
        self.printer = MockPrinter()
        self.opens = 0

        def api(server, key, **kwargs):
            result = DirectApi(self.server, key)
            result.secure = server.startswith("https://")
            return result

        def transport(settings):
            self.opens += 1
            return self.sim if settings.transport == "sim" else self.printer

        self.controller = DesktopController(self.path / "journals", api_factory=api,
                                            transport_factory=transport)

    def counts(self, settings):
        data = self.controller.balance(settings)
        return tuple(data[k] for k in ("credits_remaining", "reserved_credits", "spent_credits"))

    def test_preview_free_and_simulated_reset(self):
        plan = self.controller.preview(self.settings)
        self.assertGreater(plan.changed_count, 0)
        self.assertEqual(self.sim.write_count, 0)
        self.assertEqual(self.counts(self.settings), (3, 0, 0))
        result = self.controller.apply(self.settings, plan, confirmed=True)
        self.assertEqual(result["billing_state"], "settled")
        self.assertEqual(self.counts(self.settings), (2, 0, 1))
        self.assertEqual(self.controller.operation(self.settings, result["operation_id"])["state"], "memory_verified")
        self.assertNotIn(self.settings.key, repr(plan))
        for log in (self.path / "journals").glob("*.jsonl"):
            self.assertNotIn(self.settings.key, log.read_text())

    def test_cancel_or_missing_physical_confirmation_does_not_open_transport(self):
        plan = self.controller.preview(self.live)
        opens = self.opens
        for kwargs in ({"confirmed": True}, {"physically_replaced": True}, {}):
            with self.assertRaises(ServiceError):
                self.controller.apply(self.live, plan, **kwargs)
        self.assertEqual(self.opens, opens)
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.counts(self.live), (3, 0, 0))

    def test_different_settings_invalidate_plan(self):
        plan = self.controller.preview(self.settings)
        with self.assertRaises(ServiceError):
            self.controller.apply(replace(self.settings, server="https://other.invalid"), plan, confirmed=True)
        self.assertEqual(self.sim.write_count, 0)
        self.assertEqual(self.counts(self.settings), (3, 0, 0))

    def test_changed_memory_before_apply_aborts(self):
        plan = self.controller.preview(self.live)
        address = plan.changes[0][0]
        self.printer.memory[address] ^= 1
        with self.assertRaisesRegex(ServiceError, "zmieniły"):
            self.controller.apply(self.live, plan, confirmed=True, physically_replaced=True)
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.counts(self.live), (3, 0, 0))

    def test_changed_identity_before_apply_aborts(self):
        plan = self.controller.preview(self.live)
        self.printer.identity = replace(self.printer.identity, serial="54455354303030303032")
        with self.assertRaisesRegex(ServiceError, "zmieniły"):
            self.controller.apply(self.live, plan, confirmed=True, physically_replaced=True)
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.counts(self.live), (3, 0, 0))

    def test_http_and_sandbox_key_cannot_open_real_device(self):
        for config in (replace(self.live, server="http://192.168.10.1"),
                       replace(self.live, key=self.settings.key)):
            with self.assertRaises(ServiceError):
                self.controller.preview(config)
        self.assertEqual(self.opens, 0)

    def test_failure_does_not_spend_sandbox_credit(self):
        self.sim.fault = "disconnect"
        plan = self.controller.preview(self.settings)
        result = self.controller.apply(self.settings, plan, confirmed=True)
        self.assertEqual(result["state"], "interrupted")
        self.assertEqual(result["billing_state"], "released")
        self.assertEqual(self.counts(self.settings), (3, 0, 0))

    def test_live_holds_until_explicit_restart_readback(self):
        plan = self.controller.preview(self.live)
        ops = []
        result = self.controller.apply(self.live, plan, confirmed=True, physically_replaced=True,
                                       on_operation=ops.append)
        self.assertEqual(ops, [result["operation_id"]])
        self.assertTrue(result["restart_required"])
        self.assertEqual(self.counts(self.live), (2, 1, 0))
        writes = self.printer.write_count
        with self.assertRaises(ServiceError):
            self.controller.confirm(self.live, ops[0])
        result = self.controller.confirm(self.live, ops[0], restart_confirmed=True)
        self.assertTrue(result["post_restart_verified"])
        self.assertEqual(self.counts(self.live), (2, 0, 1))
        self.assertEqual(self.printer.write_count, writes)

    def test_no_changes_no_credit(self):
        self.sim.memory.update(dict(self.sim.profile.reset_values))
        plan = self.controller.preview(self.settings)
        self.assertEqual(plan.changed_count, 0)
        with self.assertRaises(ServiceError):
            self.controller.apply(self.settings, plan, confirmed=True)
        self.assertEqual(self.counts(self.settings), (3, 0, 0))
        self.assertEqual(self.sim.write_count, 0)

    def test_server_only_approval_for_new_model_without_client_model_list(self):
        # Artificial hardware fixture only; no new real printer is approved by this test.
        self.printer.identity = replace(self.printer.identity, model="TEST-MODEL")
        settings = replace(self.live, model="TEST-MODEL")
        synthetic = replace(self.printer.profile, model="TEST-MODEL", aliases=("TEST-MODEL",))
        mock_profiles = type("TestProfiles", (), {"get": lambda _self, identity: synthetic})()
        self.server.profiles = mock_profiles
        with self.assertRaisesRegex(ServiceError, "zweryfikowanych profili"):
            self.controller.preview(settings)
        # A controlled one-use hardware pilot is enabled entirely on the server.
        self.server.catalog.add("TEST-MODEL")
        pilot = self.server.catalog.start_pilot("TEST-MODEL",self.printer.identity.serial,self.printer.identity.firmware or "")
        preview = self.controller.preview(replace(settings,key=pilot["key"]), expected_serial=self.printer.identity.serial)
        self.assertEqual(preview.device["model"], "TEST-MODEL")
        self.assertGreater(preview.changed_count, 0)
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.counts(self.live), (3, 0, 0))

    def test_serial_changed_before_prepare_does_not_contact_profile_endpoint(self):
        from unittest.mock import patch
        with patch.object(self.server, "prepare", wraps=self.server.prepare) as prepare:
            with self.assertRaisesRegex(ServiceError, "zmieniły"):
                self.controller.preview(self.live, expected_serial="DIFFERENT")
            prepare.assert_not_called()
        self.assertEqual(self.printer.write_count, 0)
        self.assertEqual(self.counts(self.live), (3, 0, 0))
