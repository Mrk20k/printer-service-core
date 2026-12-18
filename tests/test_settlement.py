# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credit reservation, order uniqueness, post-restart settlement and migration."""
import contextlib
import dataclasses
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from printer_core.models import PrinterIdentity, ServiceError
from printer_core.status import HEADER
from printer_license.common import ApiError
from printer_license.service import LicenseService, SCHEMA


def status_hex(serial, error=False):
    serial=serial.encode("ascii")
    payload=bytes((1,1,0 if error else 4))
    if error:
        payload+=bytes((2,1,0x10))
    payload+=bytes((0x40,len(serial)))+serial
    return (HEADER+len(payload).to_bytes(2,"little")+payload).hex()


class SettlementTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.clock=100000
        self.svc=LicenseService(self.root/"db.sqlite3",allow_live=True,clock=lambda:self.clock)
        self.key=self.svc.issue_key("live",2,order_ref="allegro:TEST123")
        self.ident=PrinterIdentity("L3160 Series","54455354303030303031",firmware=None)

    def prepare(self,ident=None):
        return self.svc.prepare(self.key["key"],{"request_id":uuid4().hex,"mode":"live",
                                "device":dataclasses.asdict(ident or self.ident)})

    def authorize(self,p=None,no_change=False):
        p=p or self.prepare()
        body={"operation_id":p["operation_id"],"confirm_serial":p["device"]["serial"],
              "absorber_serviced":True,"observed":[{"address":x["address"],
              "value":x["target"] if no_change else x["target"]^1} for x in p["steps"]]}
        return self.svc.authorize(self.key["key"],body)

    def report(self,auth,state="memory_verified"):
        ok=state=="memory_verified"
        return self.svc.report(self.key["key"],{"operation_id":auth["operation_id"],"state":state,
                 "verified_changes":sum(x["write_frame"] is not None for x in auth["steps"]) if ok else 0,
                 "observed":[{"address":x["address"],"value":x["after"]} for x in auth["steps"]] if ok else None})

    def final_body(self,auth,*,error=False,changed=False,serial="TEST000001"):
        plan=self.svc.verification_plan(self.key["key"],{"operation_id":auth["operation_id"]})
        body={"operation_id":auth["operation_id"],"verification_id":plan["verification_id"],
              "device":plan["device"],"restart_confirmed":True,
              "observed":[{"address":x["address"],"value":x["target"]} for x in plan["steps"]],
              "st2_hex":status_hex(serial,error)}
        if changed:
            body["observed"][0]["value"] ^= 1
        return body

    def balance(self):
        b=self.svc.balance(self.key["key"])
        return b["credits"],b["reserved_credits"],b["spent_credits"]

    def test_order_ref_unique_and_key_not_recoverable(self):
        with self.assertRaises(ServiceError):
            self.svc.issue_key("live",1,order_ref="allegro:TEST123")
        keys=self.svc.list_keys()
        self.assertEqual(len(keys),1)
        self.assertEqual(keys[0]["order_ref"],"allegro:TEST123")
        self.assertNotIn("key",keys[0])

    def test_reserve_then_post_restart_settle(self):
        a=self.authorize()
        self.assertEqual(a["debited"],0)
        self.assertEqual(a["reserved"],1)
        self.assertEqual(self.balance(),(1,1,0))
        result=self.report(a)
        self.assertEqual(result["billing_state"],"held")
        self.assertEqual(self.balance(),(1,1,0))
        body=self.final_body(a)
        final=self.svc.finalize(self.key["key"],body)
        self.assertTrue(final["post_restart_verified"])
        self.assertEqual(final["billing_state"],"settled")
        self.assertEqual(self.balance(),(1,0,1))
        self.assertEqual(self.svc.finalize(self.key["key"],body),final)
        self.assertEqual(self.balance(),(1,0,1))

    def test_failed_live_holds_not_spent_and_cannot_reissue(self):
        a=self.authorize()
        r=self.report(a,"interrupted")
        self.assertEqual(r["billing_state"],"held")
        self.assertEqual(r["debited"],0)
        self.assertEqual(self.balance(),(1,1,0))
        with self.assertRaises(ApiError) as ctx:
            self.authorize()
        self.assertEqual(ctx.exception.status,409)
        self.assertIn(a["operation_id"],str(ctx.exception))
        self.assertEqual(self.balance(),(1,1,0))

    def test_report_not_attempted_does_not_spend(self):
        a=self.authorize()
        r=self.report(a,"not_attempted")
        self.assertEqual(r["billing_state"],"held")
        self.assertEqual(self.balance(),(1,1,0))

    def test_admin_release_once_and_retry(self):
        a=self.authorize()
        self.report(a,"interrupted")
        op=a["operation_id"]
        response=self.svc.resolve(op,"release","Verified failed operation")
        self.assertEqual(response["billing_state"],"released")
        self.assertEqual(self.balance(),(2,0,0))
        self.assertEqual(self.svc.resolve(op,"release","Repeated admin request"),response)
        with self.assertRaises(ApiError):
            self.svc.resolve(op,"settle","Conflicting decision")
        with self.assertRaises(ApiError):
            self.svc.verification_plan(self.key["key"],{"operation_id":op})
        self.assertEqual(self.balance(),(2,0,0))
        b=self.authorize()
        self.assertNotEqual(a["operation_id"],b["operation_id"])
        self.assertEqual(self.balance(),(1,1,0))

    def test_correct_readbacks_but_error_status_not_spent(self):
        a=self.authorize()
        self.report(a)
        result=self.svc.finalize(self.key["key"],self.final_body(a,error=True))
        self.assertFalse(result["post_restart_verified"])
        self.assertEqual(result["billing_state"],"held")
        self.assertEqual(self.balance(),(1,1,0))

    def test_mismatch_and_wrong_st2_serial_not_spent(self):
        a=self.authorize()
        self.report(a)
        for kwargs in ({"changed":True},{"serial":"OTHER00001"}):
            result=self.svc.finalize(self.key["key"],self.final_body(a,**kwargs))
            self.assertFalse(result["post_restart_verified"])
            self.assertEqual(self.balance(),(1,1,0))

    def test_l3160_mixed_decimal_hex_serial_post_restart(self):
        serial="TEST000025"
        mixed=serial[:8].encode("ascii").hex()+serial[-2:]
        ident=dataclasses.replace(self.ident,serial=mixed)
        a=self.authorize(self.prepare(ident))
        self.report(a)
        for wrong in ("TEST000026","TEST010025"):
            result=self.svc.finalize(self.key["key"],self.final_body(a,serial=wrong))
            self.assertFalse(result["post_restart_verified"])
            self.assertEqual(self.balance(),(1,1,0))
        result=self.svc.finalize(self.key["key"],self.final_body(a,serial=serial))
        self.assertTrue(result["post_restart_verified"])
        self.assertEqual(self.balance(),(1,0,1))

    def test_mixed_serial_mapping_is_l3160_specific_and_exact(self):
        serial="TEST000025"
        mixed=serial[:8].encode("ascii").hex()+serial[-2:]
        match=self.svc._serial_matches
        status={"serial_ascii":serial}
        self.assertTrue(match(dataclasses.replace(self.ident,serial=mixed.upper()),status))
        self.assertTrue(match(dataclasses.replace(self.ident,serial=serial.encode("ascii").hex()),status))
        self.assertTrue(match(dataclasses.replace(self.ident,serial=serial),status))
        self.assertFalse(match(dataclasses.replace(self.ident,model="L3150",serial=mixed),status))
        self.assertFalse(match(dataclasses.replace(self.ident,serial=mixed[:-2]+"26"),status))
        self.assertFalse(match(dataclasses.replace(self.ident,serial=mixed+"00"),status))
        self.assertFalse(match(dataclasses.replace(self.ident,serial=mixed),{"serial_ascii":None}))

    def test_expired_verification_requires_new_session(self):
        a=self.authorize()
        self.report(a)
        body=self.final_body(a)
        self.clock+=601
        with self.assertRaises(ApiError) as ctx:
            self.svc.finalize(self.key["key"],body)
        self.assertEqual(ctx.exception.status,410)
        new=self.final_body(a)
        self.assertNotEqual(body["verification_id"],new["verification_id"])
        with self.assertRaises(ApiError):
            self.svc.finalize(self.key["key"],body)
        self.assertTrue(self.svc.finalize(self.key["key"],new)["post_restart_verified"])
        self.assertEqual(self.balance(),(1,0,1))

    def test_lost_report_reconciled_without_new_credit(self):
        a=self.authorize()
        self.clock+=301  # Write plan expired; verification is still read-only.
        result=self.svc.finalize(self.key["key"],self.final_body(a))
        self.assertTrue(result["post_restart_verified"])
        self.assertEqual(self.balance(),(1,0,1))

    def test_unreported_release_waits_for_expiry(self):
        a=self.authorize()
        with self.assertRaises(ServiceError):
            self.svc.resolve(a["operation_id"],"release","Connection lost")
        self.clock+=301
        self.svc.resolve(a["operation_id"],"release","Expired and investigated")
        self.assertEqual(self.balance(),(2,0,0))

    def test_no_change_is_free(self):
        result=self.authorize(no_change=True)
        self.assertEqual(result["state"],"no_change")
        self.assertEqual(result["reserved"],0)
        self.assertEqual(self.balance(),(2,0,0))

    def test_parallel_different_printers_last_credit(self):
        key=self.svc.issue_key("live",1)
        self.key=key
        plans=[self.prepare(self.ident),self.prepare(PrinterIdentity("L3160","OTHER-DEVICE"))]
        def work(p):
            try:
                return self.authorize(p)["state"]
            except ApiError as exc:
                return exc.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(work,plans))
        self.assertCountEqual(result,["issued",402])
        self.assertEqual(self.balance(),(0,1,0))

    def test_concurrent_finalize_and_release_do_not_double_account(self):
        a=self.authorize()
        self.report(a)
        body=self.final_body(a)
        def release():
            try:
                return self.svc.resolve(a["operation_id"],"release","Admin investigated")["billing_state"]
            except ApiError:
                return "blocked"
        def finalize():
            try:
                return self.svc.finalize(self.key["key"],body)["billing_state"]
            except ApiError:
                return "blocked"
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(release),pool.submit(finalize)]
            states=[f.result() for f in futures]
        self.assertIn("blocked",states)
        self.assertIn(self.balance(),((2,0,0),(1,0,1)))

    def test_v1_migration_preserves_already_debited_balance(self):
        db=self.root/"legacy.sqlite3"
        lid,opid,rid=uuid4().hex,uuid4().hex,uuid4().hex
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.executescript(SCHEMA.split("CREATE TABLE IF NOT EXISTS reservations")[0])
            conn.execute("PRAGMA user_version=1")
            conn.execute("INSERT INTO licenses VALUES(?,?,?,?,?,?,?)",
                         (lid,self.svc._digest(self.key["key"]),"live",4,1,"legacy",100))
            conn.execute("INSERT INTO operations(id,license_id,request_id,identity,mode,profile,created,prepare_expires,state)"
                         " VALUES(?,?,?,?,?,?,?,?,?)",(opid,lid,rid,json.dumps(dataclasses.asdict(self.ident)),
                                                       "live","legacy",100,200,"issued"))
            conn.execute("INSERT INTO ledger(license_id,operation_id,delta,reason,created) VALUES(?,?,?,?,?)",
                         (lid,opid,-1,"write_plan_issued",100))
            conn.commit()
        old=LicenseService(db,allow_live=True,clock=lambda:self.clock)
        bal=old.balance(self.key["key"])
        self.assertEqual((bal["credits"],bal["reserved_credits"],bal["spent_credits"]),(4,0,1))
        with self.assertRaises(ServiceError):
            old.resolve(opid,"release","Do not implicitly refund legacy")
        again=LicenseService(db,allow_live=True,clock=lambda:self.clock)
        self.assertEqual(again.balance(self.key["key"]),bal)

if __name__=="__main__":
    unittest.main()
