# SPDX-License-Identifier: AGPL-3.0-or-later
"""Synthetic service-level evidence only; never communicates with a printer."""
import contextlib
from dataclasses import asdict, replace
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from printer_core.models import PrinterIdentity, ServiceError
from printer_license.common import ApiError
from printer_license.service import LicenseService
from printer_license.backup import snapshot, verify
from printer_license.catalog import LEGACY_L3160
from test_settlement import status_hex


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.s = LicenseService(self.root/"db.sqlite3",allow_live=True)
        self.regular = self.s.issue_key("live",2)["key"]
        self.ident = PrinterIdentity("L3150 Series","TEST000001",firmware="TEST-FW")
        self.s.catalog.add("Epson L3150 Series","test fixture")

    def view(self):
        with contextlib.closing(self.s._connect()) as db:
            return self.s.catalog.view(db)

    def model(self):
        return next(x for x in self.view()[0] if x["model"]=="L3150")

    def pilot(self):
        return self.s.catalog.start_pilot("L3150",self.ident.serial,self.ident.firmware)

    def prepare(self,key,ident=None,mode="live"):
        return self.s.prepare(key,{"request_id":uuid4().hex,"mode":mode,"device":asdict(ident or self.ident)})

    def authorize(self,key,plan,no_change=False):
        return self.s.authorize(key,{"operation_id":plan["operation_id"],"confirm_serial":plan["device"]["serial"],
            "absorber_serviced":True,"observed":[{"address":x["address"],
            "value":x["target"] if no_change else x["target"]^1} for x in plan["steps"]]})

    def report(self,key,a,state="memory_verified"):
        ok=state=="memory_verified"
        return self.s.report(key,{"operation_id":a["operation_id"],"state":state,
            "verified_changes":sum(x["write_frame"] is not None for x in a["steps"]) if ok else 0,
            "observed":[{"address":x["address"],"value":x["after"]} for x in a["steps"]] if ok else None})

    def final_body(self,key,a,serial=None,error=False):
        plan=self.s.verification_plan(key,{"operation_id":a["operation_id"]})
        return {"operation_id":a["operation_id"],"verification_id":plan["verification_id"],
            "device":plan["device"],"restart_confirmed":True,
            "observed":[{"address":x["address"],"value":x["target"]} for x in plan["steps"]],
            "st2_hex":status_hex(serial or plan["device"]["serial"],error)}

    def test_pilot_binding_and_success_atomic_idempotent(self):
        self.assertEqual(self.model()["status"],"added")
        with self.assertRaises(ApiError):
            self.prepare(self.regular)
        with self.assertRaises(ServiceError):
            self.s.catalog.set_public("L3150",True)
        pilot=self.pilot(); key=pilot["key"]
        self.assertEqual(self.model()["status"],"pilot")
        for identity in (replace(self.ident,serial="OTHER00001"),replace(self.ident,firmware=None),
                         replace(self.ident,model="L3160 Series")):
            with self.assertRaises(ApiError):
                self.prepare(key,identity)
        with self.assertRaises(ServiceError):
            self.s.topup(pilot["license_id"],1)
        with self.assertRaises(ServiceError):
            self.pilot()
        a=self.authorize(key,self.prepare(key))
        self.report(key,a)
        self.assertEqual(self.model()["status"],"pilot")
        body=self.final_body(key,a)
        final=self.s.finalize(key,body)
        self.assertTrue(final["post_restart_verified"])
        self.assertEqual(self.s.finalize(key,body),final)
        self.assertEqual(self.model()["status"],"verified")
        self.assertEqual(self.model()["successes"],1)
        self.assertEqual(self.model()["verified_firmware"],"TEST-FW")
        self.assertFalse(self.model()["public_current"])
        self.assertEqual(self.view()[2][0]["state"],"verified")
        self.assertEqual(self.s.balance(key)["spent_credits"],1)
        with self.assertRaises(ApiError):
            self.prepare(key)
        with self.assertRaises(ApiError):
            self.prepare(self.regular)
        self.s.catalog.set_public("L3150",True)
        self.prepare(self.regular,replace(self.ident,serial="CUSTOMER01"))
        with self.assertRaises(ApiError):
            self.prepare(self.regular,replace(self.ident,firmware="DIFFERENT"))
        planned=self.prepare(self.regular)
        self.s.catalog.set_public("L3150",False)
        with self.assertRaises(ApiError):
            self.authorize(self.regular,planned)

    def test_no_change_and_failed_post_restart_never_verify(self):
        key=self.pilot()["key"]
        a=self.authorize(key,self.prepare(key),no_change=True)
        self.assertEqual(a["state"],"no_change")
        self.assertEqual(self.s.balance(key)["credits_remaining"],1)
        a=self.authorize(key,self.prepare(key))
        self.report(key,a)
        for kwargs in ({"serial":"OTHER00001"},{"error":True}):
            self.assertFalse(self.s.finalize(key,self.final_body(key,a,**kwargs))["post_restart_verified"])
        altered=self.final_body(key,a)
        altered["observed"][0]["value"] ^= 1
        self.assertFalse(self.s.finalize(key,altered)["post_restart_verified"])
        self.assertEqual(self.model()["status"],"pilot")
        self.assertEqual(self.model()["successes"],0)
        self.assertEqual(self.s.balance(key)["reserved_credits"],1)

    def test_manual_settlement_not_verification(self):
        key=self.pilot()["key"]
        a=self.authorize(key,self.prepare(key))
        self.report(key,a,"interrupted")
        self.s.resolve(a["operation_id"],"settle","manual review")
        self.assertEqual(self.model()["status"],"added")
        self.assertEqual(self.view()[2][0]["state"],"inconclusive")

    def test_lost_report_can_settle_but_not_verify(self):
        key=self.pilot()["key"]
        a=self.authorize(key,self.prepare(key))
        self.assertTrue(self.s.finalize(key,self.final_body(key,a))["post_restart_verified"])
        self.assertEqual(self.model()["status"],"added")
        self.assertEqual(self.view()[2][0]["state"],"inconclusive")

    def test_cancelled_pilot_can_settle_but_not_verify(self):
        key=self.pilot()["key"]
        a=self.authorize(key,self.prepare(key))
        self.s.catalog.cancel_pilot("L3150")
        with self.assertRaises(ServiceError):
            self.pilot()
        with self.assertRaises(ApiError):
            self.prepare(key)
        self.report(key,a)
        self.assertTrue(self.s.finalize(key,self.final_body(key,a))["post_restart_verified"])
        self.assertEqual(self.model()["status"],"added")
        self.assertEqual(self.view()[2][0]["state"],"cancelled")

    def test_sandbox_does_not_verify_and_unknown_model_can_be_documented(self):
        key=self.s.issue_key("sandbox",1)["key"]
        a=self.authorize(key,self.prepare(key,PrinterIdentity("L3160","SIMULATED-0001"),"sandbox"))
        self.report(key,a)
        self.assertFalse(self.view()[1])
        for model in ("L3250","NOT-AVAILABLE"):
            self.s.catalog.add(model)
            with self.assertRaises(ServiceError):
                self.s.catalog.start_pilot(model,"TEST000001")
        with self.assertRaises(ServiceError):
            self.s.catalog.add("L3150")

    def test_profile_revision_blocks_public_without_losing_evidence(self):
        key=self.pilot()["key"]
        a=self.authorize(key,self.prepare(key))
        self.report(key,a)
        self.s.finalize(key,self.final_body(key,a))
        self.s.catalog.set_public("L3150",True)
        original=self.s.catalog.repository
        self.s.profiles=type("ChangedProfiles",(),{"get":lambda _,identity:
            replace(original.get(identity),read_key=original.get(identity).read_key^1)})()
        self.assertEqual(self.model()["status"],"added")
        self.assertFalse(self.model()["public_current"])
        with self.assertRaises(ApiError):
            self.prepare(self.regular)
        self.assertEqual(self.model()["successes"],1)

    def test_regular_live_success_records_history_while_paused(self):
        key=self.pilot()["key"]
        a=self.authorize(key,self.prepare(key))
        self.report(key,a)
        self.s.finalize(key,self.final_body(key,a))
        self.s.catalog.set_public("L3150",True)
        a=self.authorize(self.regular,self.prepare(self.regular))
        self.s.catalog.set_public("L3150",False)
        self.report(self.regular,a)
        self.s.finalize(self.regular,self.final_body(self.regular,a))
        self.assertEqual(self.model()["status"],"verified")
        self.assertEqual(self.model()["successes"],2)
        self.assertFalse(self.model()["public_current"])
        self.assertEqual({r["source"] for r in self.view()[1]},{"pilot","live"})

    def test_schema2_migration_preserves_licenses_and_seeds_legacy(self):
        before=self.s.balance(self.regular)
        with self.s._tx() as db:
            for t in ("diagnostic_failures","printer_verifications","printer_pilots","printer_models"):
                db.execute("DROP TABLE "+t)
            db.execute("ALTER TABLE licenses DROP COLUMN diagnostic")
            db.execute("PRAGMA user_version=2")
        self.s=LicenseService(self.s.db,allow_live=True)
        self.assertEqual(self.s.balance(self.regular),before)
        rows=self.view()[0]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["model"],"L3160")
        self.assertEqual(rows[0]["verified_profile"],LEGACY_L3160)
        self.assertTrue(rows[0]["public_current"])
        self.assertEqual(rows[0]["successes"],0)
        dest=self.root/"backup.sqlite3"
        snapshot(self.s.db,dest)
        self.assertEqual(verify(dest),5)


if __name__=="__main__":
    unittest.main()
