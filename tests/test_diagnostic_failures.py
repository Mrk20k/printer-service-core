# SPDX-License-Identifier: AGPL-3.0-or-later
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from dataclasses import replace

from fastapi.testclient import TestClient
from printer_core.models import ServiceError
from printer_core.status import HEADER
from printer_license.admin import create_app as admin_app, password_record
from printer_license.api import create_app
from printer_license.client import LicensedClient, NetworkError
from printer_license.desktop import DesktopController, Settings
from printer_license.diagnostic_trace import Trace, Reporter
from printer_license.common import ApiError
from printer_license.service import LicenseService
from printer_license.backup import verify
from test_desktop import MockPrinter
from test_license import DirectApi


class FailureTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.s=LicenseService(self.root/"db.sqlite3",allow_live=True)
        self.key=self.s.issue_key("diagnostic",0)["key"]
        self.api=DirectApi(self.s,self.key)
        self.printer=MockPrinter()
        self.printer.last_identity_response=b"MFG:EPSON;MDL:L3160 Series;SN:TEST;"
        self.client=LicensedClient(self.api,self.printer,None)

    def reports(self):
        with self.s._tx() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT payload FROM diagnostic_failures ORDER BY created,id")]

    def test_missing_preset_captures_identity_and_status_without_operation(self):
        self.printer.identity=replace(self.printer.identity,model="UNKNOWN")
        with self.assertRaisesRegex(ServiceError,"Raport diagnostyczny"):
            self.client.diagnose("UNKNOWN")
        r,=self.reports()
        self.assertEqual(r["stage"],"prepare")
        self.assertEqual(r["reason"],"preset_rejected")
        self.assertIsNone(r["operation_id"])
        self.assertEqual(r["device"]["model"],"UNKNOWN")
        self.assertEqual([x["kind"] for x in r["responses"]],["identity","status"])
        self.assertEqual(self.printer.write_count,0)
        self.assertEqual(self.s.list_operations(),[])

    def test_malformed_read_preserved(self):
        original=self.printer.exchange
        def exchange(frame):
            return b"bad reply" if frame.startswith(b"||") else original(frame)
        self.printer.exchange=exchange
        with self.assertRaises(ServiceError):
            self.client.diagnose("L3160")
        r,=self.reports()
        self.assertEqual(r["stage"],"eeprom_read")
        self.assertEqual(bytes.fromhex(r["responses"][1]["hex"]),b"bad reply")
        self.assertTrue(r["operation_id"])
        self.assertEqual(self.s.balance(self.key)["spent_credits"],0)

    def test_invalid_serial_and_redaction(self):
        original=self.printer.exchange
        def exchange(frame):
            if frame[:2]==b"st":
                payload=b"\x01\x01\x04\x19\x06SECRET\x40\x05OTHER"
                return HEADER+len(payload).to_bytes(2,"little")+payload
            return original(frame)
        self.printer.exchange=exchange
        with self.assertRaisesRegex(ServiceError,"numeru seryjnego"):
            self.client.diagnose("L3160")
        r,=self.reports()
        self.assertEqual(r["reason"],"serial_mismatch")
        status=next(x for x in r["responses"] if x["kind"]=="status")
        self.assertTrue(status["redacted"])
        self.assertNotIn(b"SECRET",bytes.fromhex(status["hex"]))
        self.assertEqual(self.printer.write_count,0)

    def test_unverified_profile_still_records_evidence(self):
        self.s.catalog.add("L3150")
        self.printer.identity=replace(self.printer.identity,model="L3150 Series")
        result=self.client.diagnose("L3150")
        self.assertFalse(result["profile_tested"])
        r,=self.reports()
        self.assertEqual(r["reason"],"profile_not_tested")
        self.assertEqual(self.printer.write_count,0)

    def test_no_device_auth_idempotency_and_private_panel(self):
        trace=Trace("auto")
        body=trace.body(unavailable=("USB",))
        with TestClient(create_app(self.s)) as http:
            headers={"Authorization":"Bearer "+self.key}
            for _ in range(2):
                response=http.post("/v2/report",headers=headers,json=body)
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json(),{"report_id":trace.id,"stored":True})
            for key in (self.s.issue_key("live",1)["key"],self.s.issue_key("sandbox",1)["key"]):
                self.assertEqual(http.post("/v2/report",headers={"Authorization":"Bearer "+key},json=body).status_code,403)
            self.assertEqual(http.get("/diagnostics",headers=headers).status_code,404)
        self.assertEqual(len(self.reports()),1)
        with TestClient(admin_app(self.s,password_record("local-password-123")),base_url="http://127.0.0.1:8765",follow_redirects=False) as admin:
            self.assertEqual(admin.get("/diagnostics").status_code,303)
            from re import search
            token=search(r'name="csrf" value="([^"]+)"',admin.get("/login").text)[1]
            self.assertEqual(admin.post("/login",data={"csrf":token,"password":"local-password-123"}).status_code,303)
            page=admin.get("/diagnostics")
            self.assertIn("Nie znaleziono drukarki",page.text)
            self.assertIn(trace.id,page.text)
            self.assertNotIn(self.key,page.text)

    def test_offline_outbox_replays_after_ack(self):
        report=Reporter(self.api,self.root)
        trace=Trace("usb")
        with patch.object(self.api,"request",side_effect=NetworkError("offline")):
            self.assertEqual(report.record(trace.body()),"queued")
        path,=report.directory.glob("*.json")
        self.assertNotIn(self.key,path.read_text())
        report.flush()
        self.assertFalse(path.exists())
        self.assertEqual(len(self.reports()),1)

    def test_transport_open_failure(self):
        settings=Settings("https://example.invalid",self.key,transport="usb")
        controller=DesktopController(self.root,api_factory=lambda *a,**kw:self.api,
                                     transport_factory=lambda s: (_ for _ in ()).throw(ServiceError("USB failure")))
        with self.assertRaises(ServiceError):
            controller.diagnose(settings)
        r,=self.reports()
        self.assertEqual(r["stage"],"transport_open")
        self.assertEqual(r["responses"],[])

    def test_bounds_and_migration_from_v4(self):
        trace=Trace("usb")
        for _ in range(100):
            trace.capture("identity",b"x"*4096)
        body=trace.body()
        self.assertGreater(body["omitted"],0)
        self.assertLessEqual(sum(len(x["hex"])//2 for x in body["responses"]),8000)
        bad={**body,"responses":[{**body["responses"][0],"hex":"xx"}]}
        with self.assertRaises(ApiError):
            self.s.report(self.key,bad)
        self.s.report(self.key,body)
        self.assertEqual(verify(self.s.db),5)
        with self.s._tx() as db:
            db.execute("DROP TABLE diagnostic_failures")
            db.execute("PRAGMA user_version=4")
        self.assertEqual(verify(self.s.db),4)
        self.s=LicenseService(self.s.db)
        self.assertEqual(self.s.balance(self.key)["kind"],"diagnostic")
        self.assertEqual(verify(self.s.db),5)
