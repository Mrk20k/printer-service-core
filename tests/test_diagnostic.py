# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only physical diagnostics; every printer and HTTP client here is a fixture."""
from dataclasses import asdict, replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from printer_core.models import PrinterIdentity, ServiceError
from printer_license.admin_returns import AdminReturns
from printer_license.api import create_app
from printer_license.backup import snapshot, verify
from printer_license.client import HttpApi, LicensedClient
from printer_license.common import ApiError, verify_frame
from printer_license.desktop import DesktopController, Settings
from printer_license.service import LicenseService
from test_desktop import MockPrinter
from test_license import DirectApi
from test_settlement import status_hex


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"licenses.sqlite3"
        self.s=LicenseService(self.db,allow_live=True)
        self.lic=self.s.issue_key("diagnostic",0,label="diagnosis")
        self.key=self.lic["key"]
        self.ident=PrinterIdentity("L3160 Series","TEST000001")
        self.live=self.s.issue_key("live",2)["key"]

    def prepare(self,ident=None,mode="diagnostic",key=None):
        return self.s.prepare(key or self.key,{"request_id":uuid4().hex,"mode":mode,
                              "device":asdict(ident or self.ident)})

    def report_body(self,plan):
        return {"operation_id":plan["operation_id"],"state":"diagnostic_read","device":plan["device"],
                "observed":[{"address":x["address"],"value":x["target"]^1} for x in plan["steps"]],
                "st2_hex":status_hex(plan["device"]["serial"])}

    def test_diagnostic_no_write_frames_and_no_credit_use(self):
        self.assertTrue(self.key.startswith("PSC-D-"))
        self.assertEqual(self.s.balance(self.key)["kind"],"diagnostic")
        self.assertEqual(self.s.balance(self.key)["credits"],0)
        self.assertNotIn(self.key.encode(),self.db.read_bytes())
        p=self.prepare()
        for x in p["steps"]:
            self.assertNotIn("write_frame",x)
            verify_frame(x["read_frame"],x["address"],p["read_width"],65)
        body=self.report_body(p)
        with patch("printer_license.service.write_frame",side_effect=AssertionError("write frame generated")):
            r=self.s.report(self.key,body)
            self.assertEqual(self.s.report(self.key,body),r)
        self.assertTrue(r["profile_tested"])
        self.assertTrue(r["reset_available"])
        self.assertGreater(r["changed_count"],0)
        self.assertEqual(r["debited"],0)
        self.assertEqual(r["billing_state"],"none")
        self.assertEqual(self.s.balance(self.key)["reserved_credits"],0)
        self.assertEqual(self.s.balance(self.key)["spent_credits"],0)
        self.assertEqual(self.s.balance(self.live)["credits_remaining"],2)
        with self.s._tx() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM printer_verifications").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM reservations").fetchone()[0],0)
        self.assertEqual(self.s.list_operations()[0]["mode"],"diagnostic")

    def test_l3160_mixed_decimal_hex_serial_diagnostic(self):
        # Synthetic serial with the same representation observed on an L3160.
        serial = "TEST000025"
        mixed = serial[:8].encode("ascii").hex() + serial[-2:]
        p=self.prepare(replace(self.ident,serial=mixed))
        body=self.report_body(p)
        for incorrect in ("TEST000026","TEST000125","TEST00002", "TEST0000AA"):
            with self.assertRaises(ApiError) as err:
                self.s.report(self.key,{**body,"st2_hex":status_hex(incorrect)})
            self.assertEqual(err.exception.status,409)
        result=self.s.report(self.key,{**body,"st2_hex":status_hex(serial)})
        self.assertTrue(result["profile_tested"])
        self.assertTrue(result["reset_available"])
        self.assertEqual(self.s.balance(self.key)["spent_credits"],0)

    def test_api_cannot_authorize_write_even_for_diagnostic_prepared_plan(self):
        with TestClient(create_app(self.s)) as http:
            headers={"Authorization":"Bearer "+self.key}
            for mode in ("live","sandbox"):
                result=http.post("/v2/prepare",headers=headers,json={"request_id":uuid4().hex,"mode":mode,"device":asdict(self.ident)})
                self.assertEqual(result.status_code,403)
            p=self.prepare()
            write={"operation_id":p["operation_id"],"confirm_serial":self.ident.serial,
                   "absorber_serviced":True,"observed":self.report_body(p)["observed"]}
            self.assertEqual(http.post("/v2/authorize",headers=headers,json=write).status_code,403)
            self.assertEqual(http.post("/v2/report",headers=headers,json={"operation_id":p["operation_id"],
                             "state":"memory_verified","verified_changes":1,"observed":write["observed"]}).status_code,403)
            self.assertEqual(http.post("/v2/verification_plan",headers=headers,json={"operation_id":p["operation_id"]}).status_code,403)
            live=self.prepare(mode="live",key=self.live)
            write["operation_id"]=live["operation_id"]
            self.assertEqual(http.post("/v2/authorize",headers=headers,json=write).status_code,403)
            self.assertEqual(http.post("/v2/report",headers={"Authorization":"Bearer "+self.live},
                             json=self.report_body(p)).status_code,403)
        self.assertEqual(self.s.balance(self.live)["credits"],2)

    def test_candidate_profile_read_without_marking_model_tested(self):
        self.s.catalog.add("L3150")
        p=self.prepare(replace(self.ident,model="L3150 Series"))
        r=self.s.report(self.key,self.report_body(p))
        self.assertFalse(r["profile_tested"])
        self.assertFalse(r["reset_available"])
        with self.s._tx() as c:
            self.assertEqual(self.s.catalog.view(c)[0][0]["status"],"added")
        with self.assertRaises(ApiError):
            self.prepare(replace(self.ident,model="UNSUPPORTED"))

    def test_bad_evidence_and_revocation(self):
        p=self.prepare()
        body=self.report_body(p)
        with self.assertRaises(ApiError):
            self.s.report(self.key,{**body,"st2_hex":status_hex("OTHER")})
        with self.assertRaises(ApiError):
            self.s.report(self.key,{**body,"observed":body["observed"][:-1]})
        with self.assertRaises(ServiceError):
            self.s.topup(self.lic["license_id"],1)
        with self.assertRaises(ServiceError):
            AdminReturns(self.s).request(self.lic["license_id"],"not an order")
        with self.assertRaises(ServiceError):
            self.s.issue_key("diagnostic",1)
        self.s.revoke(self.lic["license_id"])
        with self.assertRaises(ApiError):
            self.s.report(self.key,body)
        with self.assertRaises(ApiError):
            self.prepare()

    def test_cleartext_sandbox_and_client_reset_forbidden(self):
        with self.assertRaises(ServiceError):
            HttpApi("http://127.0.0.1:8080",self.key,insecure_sandbox=True)
        with TestClient(create_app(self.s,sandbox_only=True)) as http:
            self.assertEqual(http.get("/v2/balance",headers={"Authorization":"Bearer "+self.key}).status_code,403)
        printer=MockPrinter()
        c=LicensedClient(DirectApi(self.s,self.key),printer,None)
        with self.assertRaises(ServiceError):
            c.reset("L3160",apply=True,absorber_serviced=True,confirm_serial=printer.identity.serial)
        self.assertEqual(printer.write_count,0)

    def test_client_diagnostic_uses_reads_and_status_only(self):
        printer=MockPrinter()
        memory=dict(printer.memory)
        api=DirectApi(self.s,self.key)
        controller=DesktopController(self.root/"journals",api_factory=lambda *a,**kw:api,
                                     transport_factory=lambda config:printer)
        settings=Settings("https://example.invalid",self.key,transport="usb")
        with patch.object(self.s,"authorize",side_effect=AssertionError("unexpected authorise")), \
             patch.object(printer,"exchange",wraps=printer.exchange) as exchange:
            r=controller.diagnose(settings,expected_serial=printer.identity.serial)
            self.assertTrue(r["reset_available"])
            self.assertFalse(any(c.args[0][:2]==b"||" and c.args[0][6]==66 for c in exchange.call_args_list))
        self.assertEqual(printer.memory,memory)
        self.assertEqual(printer.write_count,0)
        with self.assertRaises(ServiceError):
            controller.apply(settings,None,confirmed=True,physically_replaced=True)

    def test_diagnostics_are_rate_limited_and_read_allowed_without_live(self):
        self.s.allow_live=False
        self.s.hourly_prepare_limit=1
        p=self.prepare()
        result=self.s.report(self.key,self.report_body(p))
        self.assertTrue(result["profile_tested"])
        self.assertFalse(result["reset_available"])
        with self.assertRaises(ApiError) as err:
            self.prepare()
        self.assertEqual(err.exception.status,429)
        with self.assertRaises(ApiError):
            self.prepare(self.ident,mode="live",key=self.live)

    def test_schema3_upgrade_keeps_previous_licenses_and_catalog(self):
        # A v3 DB must not contain diagnostic rows or constraint; create fixture
        # by dropping the new column before program restart.
        before=self.s.balance(self.live)
        with self.s._tx() as c:
            c.execute("DELETE FROM ledger WHERE license_id=?",(self.lic["license_id"],))
            c.execute("DELETE FROM licenses WHERE id=?",(self.lic["license_id"],))
            c.execute("DROP TABLE IF EXISTS diagnostic_failures")
            c.execute("ALTER TABLE licenses DROP COLUMN diagnostic")
            c.execute("PRAGMA user_version=3")
        old=snapshot(self.db,self.root/"old.sqlite3")
        self.assertEqual(verify(old),3)
        upgraded=LicenseService(self.db,allow_live=True)
        self.assertEqual(upgraded.balance(self.live),before)
        self.assertEqual(verify(self.db),5)
        self.assertTrue(upgraded.issue_key("diagnostic",0)["key"].startswith("PSC-D-"))
        with upgraded._tx() as c:
            self.assertEqual(upgraded.catalog.view(c)[0][0]["model"],"L3160")


if __name__=="__main__":
    unittest.main()
