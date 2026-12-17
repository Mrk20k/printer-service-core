# SPDX-License-Identifier: AGPL-3.0-or-later
import contextlib
import dataclasses
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from printer_core.cli import main
from printer_core.journal import JsonlJournal
from printer_core.lab import LabEngine, Snapshot, load_snapshot, _digest
from printer_core.models import ServiceError
from printer_core.profiles import TomlProfiles
from printer_core.status import HEADER, decode_st2
from printer_core.transports import Simulator, LAB_COUNTER_ADDRESSES, LAB_FULL_VALUE


class LabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = TomlProfiles()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "backup.json"
        self.t = Simulator("L3160", self.repo, lab_mode=True)
        self.e = LabEngine(self.t, self.repo, JsonlJournal(self.root / "journals"))

    def backup(self):
        return self.e.backup("L3160", self.path)

    def reset(self):
        return self.e.execute(self.e.prepare("L3160"), absorber_serviced=True,
                              confirmed_serial=self.t.identity.serial)

    def test_backup_read_only_roundtrip(self):
        before = self.t.memory.copy()
        snap = self.backup()
        self.assertEqual(self.t.write_count, 0)
        self.assertEqual(dict(snap.cells), before)
        self.assertEqual(load_snapshot(self.path), snap)
        self.assertEqual(len(snap.cells), 10)

    def test_backup_refuses_overwrite(self):
        self.backup()
        original = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.backup()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.t.write_count, 0)

    def test_backup_no_serial(self):
        self.t.identity = dataclasses.replace(self.t.identity, serial="")
        with self.assertRaises(ServiceError):
            self.backup()
        self.assertFalse(self.path.exists())

    def test_backup_detects_unstable_memory(self):
        original = self.e._read
        calls = 0
        def changing(profile, address):
            nonlocal calls
            calls += 1
            value = original(profile, address)
            return value ^ 1 if calls == 11 else value
        self.e._read = changing
        with self.assertRaises(ServiceError):
            self.backup()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.t.write_count, 0)

    def test_backup_fault_never_writes(self):
        self.t.fault = "read"
        with self.assertRaises(ServiceError):
            self.backup()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.t.write_count, 0)

    def test_checksum_rejects_corruption(self):
        self.backup()
        data = json.loads(self.path.read_text())
        data["cells"][0]["value"] ^= 1
        self.path.write_text(json.dumps(data))
        with self.assertRaises(ServiceError):
            load_snapshot(self.path)

    def test_bad_json_rejected(self):
        self.path.write_text("{")
        with self.assertRaises(ServiceError):
            load_snapshot(self.path)

    def test_recomputed_checksum_does_not_allow_invalid_value_or_duplicates(self):
        snap = self.backup()
        for change in ({"address": 48, "value": 256}, {"address": 48, "value": True},
                       {"address": snap.cells[1][0], "value": 0}):
            data = snap.payload()
            data["cells"][0] = change
            with self.assertRaises(ServiceError):
                Snapshot.from_document({**data, "sha256": _digest(data)})

    def test_restore_exact_after_reset(self):
        snap = self.backup()
        self.assertEqual(self.reset().state, "memory_verified")
        plan = self.e.preview_restore("L3160", load_snapshot(self.path))
        result = self.e.restore(plan, snap, confirmed_serial=self.t.identity.serial)
        self.assertEqual(result.state, "memory_verified")
        self.assertEqual(self.t.memory, dict(snap.cells))
        log = (self.root / "journals" / (result.operation_id + ".jsonl")).read_text().splitlines()
        self.assertEqual(json.loads(log[0])["backup_id"], snap.backup_id)
        self.assertEqual(json.loads(log[0])["kind"], "restore")

    def test_restore_other_serial(self):
        snap = self.backup()
        self.t.identity = dataclasses.replace(self.t.identity, serial="OTHER")
        with self.assertRaises(ServiceError):
            self.e.preview_restore("L3160", snap)
        self.assertEqual(self.t.write_count, 0)

    def test_restore_other_firmware_or_profile(self):
        snap = self.backup()
        bad = dataclasses.replace(snap, profile_fingerprint="0" * 64)
        with self.assertRaises(ServiceError):
            self.e.preview_restore("L3160", bad)
        self.t.identity = dataclasses.replace(self.t.identity, firmware="OTHER")
        with self.assertRaises(ServiceError):
            self.e.preview_restore("L3160", snap)
        self.assertEqual(self.t.write_count, 0)

    def test_restore_simulated_backup_rejected_on_live(self):
        snap = self.backup()
        self.t.simulated = False
        with self.assertRaises(ServiceError):
            self.e.preview_restore("L3160", snap)
        self.assertEqual(self.t.write_count, 0)

    def test_restore_incomplete_or_extra_address(self):
        snap = self.backup()
        for cells in (snap.cells[:-1], snap.cells + ((900, 0),)):
            with self.assertRaises(ServiceError):
                self.e.preview_restore("L3160", dataclasses.replace(snap, cells=cells))
        self.assertEqual(self.t.write_count, 0)

    def test_restore_requires_serial_and_fresh_plan(self):
        snap = self.backup()
        plan = self.e.preview_restore("L3160", snap)
        with self.assertRaises(ServiceError):
            self.e.restore(plan, snap, confirmed_serial="WRONG")
        self.t.memory[48] ^= 1
        with self.assertRaises(ServiceError):
            self.e.restore(plan, snap, confirmed_serial=self.t.identity.serial)
        self.assertEqual(self.t.write_count, 0)

    def test_restore_tampered_plan(self):
        snap = self.backup()
        plan = self.e.preview_restore("L3160", snap)
        a, b, v = plan.changes[0]
        bad = dataclasses.replace(plan, changes=((a,b,v ^ 1),) + plan.changes[1:])
        with self.assertRaises(ServiceError):
            self.e.restore(bad, snap, confirmed_serial=self.t.identity.serial)
        self.assertEqual(self.t.write_count, 0)

    def test_live_restore_requires_service_and_no_printing(self):
        # Treat mock as live to exercise gates; no physical device is connected.
        self.t.simulated = False
        snap = self.backup()
        plan = self.e.preview_restore("L3160", snap)
        for serviced, no_print in ((False,False),(True,False),(False,True)):
            with self.assertRaises(ServiceError):
                self.e.restore(plan, snap, confirmed_serial=self.t.identity.serial,
                               absorber_serviced=serviced, no_printing_since_backup=no_print)
        self.assertEqual(self.t.write_count, 0)

    def test_live_restore_refuses_unexpected_memory(self):
        self.t.simulated = False
        snap = self.backup()
        self.t.memory[48] = 123
        with self.assertRaises(ServiceError):
            self.e.preview_restore("L3160", snap)
        self.assertEqual(self.t.write_count, 0)

    def test_live_restore_partial_reset_mock(self):
        self.t.simulated = False
        snap = self.backup()
        # Emulate an interrupted write without any later printing.
        self.t.memory[48] = dict(self.t.profile.reset_values)[48]
        plan = self.e.preview_restore("L3160", snap)
        result = self.e.restore(plan, snap, confirmed_serial=self.t.identity.serial,
                                absorber_serviced=True, no_printing_since_backup=True)
        self.assertEqual(result.state, "memory_verified")
        self.assertEqual(dict(snap.cells), self.t.memory)

    def test_restore_fault_stops_and_keeps_backup(self):
        snap = self.backup()
        self.reset()
        self.t.write_count = 0
        self.t.fault = "disconnect"
        plan = self.e.preview_restore("L3160", snap)
        result = self.e.restore(plan, snap, confirmed_serial=self.t.identity.serial)
        self.assertEqual(result.state, "interrupted")
        self.assertEqual(self.t.write_count, 2)
        self.assertEqual(load_snapshot(self.path), snap)

    def test_overflow_is_sim_only(self):
        self.t.simulated = False
        with self.assertRaises(ServiceError):
            self.e.preview_overflow("L3160")
        with self.assertRaises(ServiceError):
            self.e.cycle("L3160", self.path, confirmed_serial=self.t.identity.serial)
        self.assertEqual(self.t.write_count, 0)
        self.assertFalse(self.path.exists())

    def test_overflow_wrong_model_or_normal_sim(self):
        t = Simulator("L3150", self.repo)
        e = LabEngine(t, self.repo, self.e.journal)
        with self.assertRaises(ServiceError):
            e.preview_overflow("L3150")
        self.assertEqual(t.write_count, 0)

    def test_overflow_confirms_synthetic_error(self):
        plan = self.e.preview_overflow("L3160")
        self.assertEqual(self.t.write_count, 0)
        result = self.e.overflow(plan, confirmed_serial=self.t.identity.serial)
        self.assertEqual(result.state, "memory_verified")
        self.assertEqual(int.from_bytes(bytes(self.t.memory[a] for a in LAB_COUNTER_ADDRESSES), "little"),
                         LAB_FULL_VALUE)
        self.assertEqual(decode_st2(self.e.raw_status("L3160"))["error_code"], "10")
        self.reset()
        self.assertEqual(decode_st2(self.e.raw_status("L3160"))["state"], "idle")

    def test_full_cycle(self):
        before = self.t.memory.copy()
        result = self.e.cycle("L3160", self.path, confirmed_serial=self.t.identity.serial)
        self.assertTrue(result["restored_exactly"])
        self.assertEqual([x["synthetic_counter_pct"] for x in result["stages"]], [30,0,100,0,30])
        self.assertEqual([x["state"] for x in result["stages"]], ["idle","idle","error","idle","idle"])
        self.assertEqual(self.t.memory, before)
        self.assertEqual(self.t.memory, dict(load_snapshot(self.path).cells))

    def test_cycle_stops_on_fault(self):
        self.t.fault = "ignored"
        with self.assertRaises(ServiceError):
            self.e.cycle("L3160", self.path, confirmed_serial=self.t.identity.serial)
        self.assertEqual(self.t.write_count, 2)
        self.assertTrue(self.path.exists())

    def test_cli_no_network_on_lab_cycle_or_overflow(self):
        for action in ("lab-cycle","simulate-overflow"):
            with patch("printer_core.cli.SnmpTransport") as transport:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                    main([action, "--transport", "snmp", "--ip", "192.168.1.50", "--model", "L3160",
                          "--backup-file", str(self.path)])
                self.assertEqual(exc.exception.code, 2)
                transport.assert_not_called()

    def test_cli_cycle_dry_run_and_success(self):
        args = ["lab-cycle","--model","L3160","--backup-file",str(self.path),
                "--journal-dir",str(self.root / "cli")]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(args), 0)
        self.assertIn("TRYB PLANU", out.getvalue())
        self.assertFalse(self.path.exists())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(args + ["--apply","--confirm-serial","SIMULATED-0001"]), 0)
        self.assertTrue(json.loads(out.getvalue())["restored_exactly"])


class StatusTests(unittest.TestCase):
    @staticmethod
    def frame(payload):
        return b"\x00" + HEADER + len(payload).to_bytes(2, "little") + payload

    def test_decoded_frames(self):
        # Synthetic TLV fixture; no real customer's serial or printer data.
        payload = bytes.fromhex("01 01 04 06 02 01 00 28 04 ff 01 00 00 40 0a") + b"TEST000001"
        status = decode_st2(self.frame(payload))
        self.assertEqual(status["state"], "idle")
        self.assertIsNone(status["error_code"])
        self.assertEqual(status["serial_ascii"], "TEST000001")
        self.assertEqual(status["fields"][2]["name"], "unknown")

    def test_error(self):
        status = decode_st2(self.frame(bytes.fromhex("01 01 00 02 01 10")))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["error_code"], "10")

    def test_invalid_length_and_fields(self):
        for frame in (b"not-ST2", self.frame(b"\x01\x01\x04")[:-1],
                      self.frame(b"\x01\x02\x04"), self.frame(b"\x01"),
                      self.frame(bytes.fromhex("01 01 04 01 01 00")),
                      self.frame(bytes.fromhex("01 01 04 02 02 00 00"))):
            with self.subTest(frame=frame), self.assertRaises(ServiceError):
                decode_st2(frame)

if __name__ == "__main__":
    unittest.main()
