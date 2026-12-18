# SPDX-License-Identifier: AGPL-3.0-or-later
import contextlib
import dataclasses
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from printer_core.journal import JsonlJournal
from printer_core.models import PrinterIdentity, ServiceError
from printer_core.profiles import TomlProfiles
from printer_core.protocol import write_frame
from printer_core.transports import Simulator
from printer_license.common import ApiError, SandboxProfiles
from printer_license.client import HttpApi, LicensedClient, NetworkError
from printer_license.service import LicenseService

try:
    from fastapi.testclient import TestClient
    from printer_license.api import create_app
    HAS_HTTP = True
except ImportError:
    HAS_HTTP = False


class DirectApi:
    """Transport-independent fixture; actual HTTP routes tested separately."""
    secure = True
    def __init__(self, service,key):
        self.service,self.key = service,key
    def request(self, method,path,body=None):
        if path == "/v2/balance":
            return self.service.balance(self.key)
        return getattr(self.service,path.rsplit("/",1)[1])(self.key,body)


class LicenseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.time=100000
        self.svc=LicenseService(self.root/"state.sqlite3",clock=lambda:self.time)
        self.key=self.svc.issue_key("sandbox",1)
        self.identity=PrinterIdentity("L3160","SIMULATED-0001",firmware="SIM")
        self.profile=SandboxProfiles().get(self.identity)

    def prepare(self, key=None, mode="sandbox", device=None, request_id=None, svc=None):
        return (svc or self.svc).prepare(key or self.key["key"],{"request_id":request_id or uuid4().hex,
                    "mode":mode,"device":dataclasses.asdict(device or self.identity)})

    def body(self, prep, *, no_change=False, confirm=None, serviced=False):
        return {"operation_id":prep["operation_id"],"confirm_serial":confirm or prep["device"]["serial"],
                "absorber_serviced":serviced,
                "observed":[{"address":s["address"],"value":s["target"] if no_change else s["target"] ^ 1}
                            for s in prep["steps"]]}

    def test_issue_hash_only_and_balance(self):
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)
        self.assertNotIn("key",self.svc.list_keys()[0])
        self.assertNotIn("digest",self.svc.list_keys()[0])
        self.assertNotIn(self.key["key"].encode(),(self.root/"state.sqlite3").read_bytes())

    def test_bad_key(self):
        with self.assertRaises(ApiError) as ctx:
            self.svc.balance("PSC-S-"+"x"*43)
        self.assertEqual(ctx.exception.status,401)

    def test_prepare_no_debit_no_write_frames(self):
        plan=self.prepare()
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)
        self.assertNotIn("write_frame",json.dumps(plan))
        self.assertEqual(plan["mode"],"sandbox")

    def test_prepare_idempotent_and_bound(self):
        req=uuid4().hex
        a=self.prepare(request_id=req)
        b=self.prepare(request_id=req)
        self.assertEqual(a,b)
        with self.assertRaises(ApiError):
            self.prepare(request_id=req,device=dataclasses.replace(self.identity,firmware="DIFFERENT"))

    def test_authorize_one_reservation_idempotent(self):
        body=self.body(self.prepare())
        a=self.svc.authorize(self.key["key"],body)
        b=self.svc.authorize(self.key["key"],body)
        self.assertEqual(a,b)
        self.assertEqual(a["debited"],0)
        self.assertEqual(a["reserved"],1)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)
        self.assertEqual(self.svc.balance(self.key["key"])["reserved_credits"],1)
        self.assertEqual(self.svc.balance(self.key["key"])["spent_credits"],0)
        with contextlib.closing(self.svc._connect()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ledger WHERE delta=-1").fetchone()[0],1)

    def test_authorize_no_change_no_debit(self):
        plan=self.svc.authorize(self.key["key"],self.body(self.prepare(),no_change=True))
        self.assertEqual(plan["state"],"no_change")
        self.assertEqual(plan["debited"],0)
        self.assertTrue(all(x["write_frame"] is None for x in plan["steps"]))
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)

    def test_bad_observed_or_serial(self):
        prep=self.prepare()
        bad=self.body(prep,confirm="WRONG")
        with self.assertRaises(ApiError):
            self.svc.authorize(self.key["key"],bad)
        bad=self.body(prep)
        bad["observed"][0]["address"]=999
        with self.assertRaises(ApiError):
            self.svc.authorize(self.key["key"],bad)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)

    def test_idempotent_conflict_if_reading_changed(self):
        body=self.body(self.prepare())
        self.svc.authorize(self.key["key"],body)
        body["observed"][0]["value"] ^= 1
        with self.assertRaises(ApiError) as ctx:
            self.svc.authorize(self.key["key"],body)
        self.assertEqual(ctx.exception.status,409)

    def test_cross_license(self):
        body=self.body(self.prepare())
        other=self.svc.issue_key("sandbox",5)["key"]
        with self.assertRaises(ApiError) as ctx:
            self.svc.authorize(other,body)
        self.assertEqual(ctx.exception.status,404)

    def test_sandbox_key_cannot_authorize_live(self):
        with self.assertRaises(ApiError) as ctx:
            self.prepare(mode="live")
        self.assertEqual(ctx.exception.status,403)

    def test_live_disabled(self):
        key=self.svc.issue_key("live",1)["key"]
        with self.assertRaises(ApiError) as ctx:
            self.prepare(key=key,mode="live",device=PrinterIdentity("L3160","TEST-DEVICE"))
        self.assertEqual(ctx.exception.status,403)

    def test_live_only_verified_model_and_physical_confirmation(self):
        live=LicenseService(self.svc.db,allow_live=True,clock=lambda:self.time)
        key=live.issue_key("live",1)["key"]
        with self.assertRaises(ApiError):
            self.prepare(key=key,mode="live",device=PrinterIdentity("L3250","TEST"),svc=live)
        with self.assertRaises(ApiError):
            self.prepare(key=key,mode="live",device=self.identity,svc=live)
        prep=self.prepare(key=key,mode="live",device=PrinterIdentity("L3160","TEST-DEVICE"),svc=live)
        with self.assertRaises(ApiError):
            live.authorize(key,self.body(prep))
        result=live.authorize(key,self.body(prep,serviced=True))
        self.assertEqual(result["debited"],0)
        self.assertEqual(result["reserved"],1)
        real=TomlProfiles().get(PrinterIdentity("L3160","TEST-DEVICE"))
        item=result["steps"][0]
        self.assertEqual(item["write_frame"],write_frame(real,item["address"],item["after"]).hex())
        self.assertNotEqual(item["write_frame"],write_frame(self.profile,item["address"],item["after"]).hex())
        # Synthetic sandbox credentials are not the real profile's credentials.
        self.assertNotEqual(self.profile.write_key,real.write_key)
        self.assertNotEqual(self.profile.read_key,real.read_key)

    def test_expired_prepared_does_not_debit(self):
        body=self.body(self.prepare())
        self.time+=601
        with self.assertRaises(ApiError) as ctx:
            self.svc.authorize(self.key["key"],body)
        self.assertEqual(ctx.exception.status,410)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)

    def test_expired_issued_not_refunded_or_reissued(self):
        body=self.body(self.prepare())
        self.svc.authorize(self.key["key"],body)
        self.time+=301
        with self.assertRaises(ApiError) as ctx:
            self.svc.authorize(self.key["key"],body)
        self.assertEqual(ctx.exception.status,410)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)

    def test_parallel_last_credit(self):
        bodies=[self.body(self.prepare()),self.body(self.prepare())]
        def call(body):
            try:
                return self.svc.authorize(self.key["key"],body)["state"]
            except ApiError as exc:
                return exc.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(call,bodies))
        self.assertCountEqual(result,["issued",409])
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)

    def test_parallel_same_operation(self):
        body=self.body(self.prepare())
        with ThreadPoolExecutor(max_workers=4) as pool:
            result=list(pool.map(lambda _:self.svc.authorize(self.key["key"],body),range(4)))
        self.assertTrue(all(x==result[0] for x in result))
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)

    def test_report_idempotent_and_no_reissue(self):
        plan=self.svc.authorize(self.key["key"],self.body(self.prepare()))
        report={"operation_id":plan["operation_id"],"state":"memory_verified",
                "verified_changes":sum(x["write_frame"] is not None for x in plan["steps"]),
                "observed":[{"address":x["address"],"value":x["after"]} for x in plan["steps"]]}
        self.assertEqual(self.svc.report(self.key["key"],report),self.svc.report(self.key["key"],report))
        report["state"]="interrupted"
        report["observed"]=None
        with self.assertRaises(ApiError):
            self.svc.report(self.key["key"],report)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)

    def test_revoke_and_topup(self):
        self.assertEqual(self.svc.topup(self.key["license_id"],3)["credits"],4)
        self.svc.revoke(self.key["license_id"])
        with self.assertRaises(ApiError):
            self.svc.balance(self.key["key"])

    def test_report_after_revocation(self):
        p=self.svc.authorize(self.key["key"],self.body(self.prepare()))
        self.svc.revoke(self.key["license_id"])
        self.assertTrue(self.svc.report(self.key["key"],{"operation_id":p["operation_id"],
                                                        "state":"interrupted","verified_changes":0,"observed":None})["reported"])

    def client(self,fault=None,api=None):
        t=Simulator("L3160",SandboxProfiles(),lab_mode=True,fault=fault)
        c=LicensedClient(api or DirectApi(self.svc,self.key["key"]),t,
                         JsonlJournal(self.root/"journal"),clock=lambda:self.time)
        return t,c

    def test_client_preview_and_reset(self):
        t,c=self.client()
        result=c.reset("L3160")
        self.assertEqual(result["state"],"preview")
        self.assertEqual(t.write_count,0)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)
        result=c.reset("L3160",apply=True,confirm_serial=t.identity.serial)
        self.assertEqual(result["state"],"memory_verified")
        self.assertEqual(result["verified_changes"],2)
        self.assertTrue(result["reported"])
        self.assertEqual(result["debited"],1)
        self.assertEqual(result["credits_remaining"],0)
        logs="".join(p.read_text() for p in (self.root/"journal").glob("*.jsonl"))
        self.assertNotIn(self.key["key"],logs)
        self.assertNotIn("write_frame",logs)
        self.assertEqual(self.svc.list_operations()[0]["state"] in ("memory_verified","prepared"),True)
        # Repeated no-op reset on same simulated printer does not spend another credit.
        result=c.reset("L3160",apply=True,confirm_serial=t.identity.serial)
        self.assertEqual(result["state"],"no_change")
        self.assertEqual(result["debited"],0)

    def test_sandbox_fault_releases_credit(self):
        t,c=self.client(fault="ignored")
        result=c.reset("L3160",apply=True,confirm_serial=t.identity.serial)
        self.assertEqual(result["state"],"interrupted")
        self.assertTrue(result["reported"])
        self.assertEqual(t.write_count,2)
        self.assertEqual(result["billing_state"],"released")
        self.assertEqual(result["debited"],0)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)

    def test_network_retry_authorize_once(self):
        underlying=DirectApi(self.svc,self.key["key"])
        class Lost(DirectApi):
            lost=False
            def request(self,method,path,body=None):
                out=underlying.request(method,path,body)
                if path == "/v2/authorize" and not self.lost:
                    self.lost=True
                    raise NetworkError("Lost response after debit")
                return out
        t,c=self.client(api=Lost(self.svc,self.key["key"]))
        result=c.reset("L3160",apply=True,confirm_serial=t.identity.serial)
        self.assertEqual(result["state"],"memory_verified")
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)

    def test_bad_frame_never_sent(self):
        underlying=DirectApi(self.svc,self.key["key"])
        class Bad(DirectApi):
            def request(self,method,path,body=None):
                out=underlying.request(method,path,body)
                if path == "/v2/authorize":
                    for step in out["steps"]:
                        if step["write_frame"] is not None:
                            step["write_frame"]="00"
                            break
                return out
        t,c=self.client(api=Bad(self.svc,self.key["key"]))
        with self.assertRaises(ServiceError):
            c.reset("L3160",apply=True,confirm_serial=t.identity.serial)
        self.assertEqual(t.write_count,0)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],0)

    def test_live_end_to_end_mock_without_physical_hardware(self):
        live=LicenseService(self.svc.db,allow_live=True,clock=lambda:self.time)
        key=live.issue_key("live",1)["key"]
        transport=Simulator("L3160",TomlProfiles(),lab_mode=True)
        transport.simulated=False
        transport.identity=PrinterIdentity("L3160","TEST-DEVICE",firmware="MOCK")
        client=LicensedClient(DirectApi(live,key),transport,JsonlJournal(self.root/"live-journal"),
                              clock=lambda:self.time)
        with self.assertRaises(ServiceError):
            client.reset("L3160",apply=True,confirm_serial="TEST-DEVICE")
        self.assertEqual(transport.write_count,0)
        self.assertEqual(live.balance(key)["credits"],1)
        result=client.reset("L3160",apply=True,confirm_serial="TEST-DEVICE",absorber_serviced=True)
        self.assertEqual(result["state"],"memory_verified")
        self.assertTrue(result["restart_required"])
        self.assertTrue(result["reported"])
        self.assertEqual(result["billing_state"],"held")
        self.assertEqual(result["debited"],0)
        self.assertEqual(live.balance(key)["credits"],0)
        self.assertEqual(live.balance(key)["spent_credits"],0)
        result=client.confirm("L3160",result["operation_id"],restart_confirmed=True)
        self.assertTrue(result["post_restart_verified"])
        self.assertEqual(result["billing_state"],"settled")
        self.assertEqual(live.balance(key)["spent_credits"],1)
        self.assertEqual(live.balance(key)["reserved_credits"],0)

    def test_client_wrong_serial_does_not_debit(self):
        t,c=self.client()
        with self.assertRaises(ServiceError):
            c.reset("L3160",apply=True,confirm_serial="WRONG")
        self.assertEqual(t.write_count,0)
        self.assertEqual(self.svc.balance(self.key["key"])["credits"],1)

    def test_http_client_descriptive_user_agent(self):
        from unittest.mock import patch, MagicMock
        api = HttpApi("https://example.invalid", self.key["key"])
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"status":"ok"}'
        with patch.object(api.opener, "open", return_value=response) as opened:
            self.assertEqual(api.request("GET", "/v2/balance"), {"status": "ok"})
            req = opened.call_args.args[0]
            self.assertTrue(req.get_header("User-agent").startswith("PrinterPampersReset/"))
            self.assertIn("API/2", req.get_header("User-agent"))
            self.assertNotIn(self.key["key"], req.get_header("User-agent"))

    def test_http_client_requires_tls_for_live_and_local_opt_in(self):
        sandbox=self.key["key"]
        live=self.svc.issue_key("live",1)["key"]
        with self.assertRaises(ServiceError):
            HttpApi("http://127.0.0.1:8000",sandbox)
        with self.assertRaises(ServiceError):
            HttpApi("http://127.0.0.1:8000",live,insecure_sandbox=True)
        with self.assertRaises(ServiceError):
            HttpApi("http://8.8.8.8",sandbox,insecure_sandbox=True)
        self.assertFalse(HttpApi("http://192.168.1.50:8000",sandbox,insecure_sandbox=True).secure)


@unittest.skipUnless(HAS_HTTP, "Install .[test] to run HTTP route tests")
class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.svc=LicenseService(Path(self.temp.name)/"db.sqlite3")
        self.key=self.svc.issue_key("sandbox",2)["key"]
        self.headers={"Authorization":"Bearer "+self.key}

    def test_routes(self):
        with TestClient(create_app(self.svc,sandbox_only=True)) as c:
            self.assertEqual(c.get("/health").json()["status"],"ok")
            self.assertEqual(c.get("/v2/balance").status_code,401)
            self.assertEqual(c.get("/v2/balance",headers=self.headers).json()["credits"],2)
            payload={"request_id":uuid4().hex,"mode":"sandbox",
                     "device":dataclasses.asdict(PrinterIdentity("L3160","SIMULATED-0001",firmware="SIM"))}
            p=c.post("/v2/prepare",json=payload,headers=self.headers)
            self.assertEqual(p.status_code,200)
            body={"operation_id":p.json()["operation_id"],"confirm_serial":"SIMULATED-0001","absorber_serviced":False,
                  "observed":[{"address":s["address"],"value":s["target"] ^ 1} for s in p.json()["steps"]]}
            q=c.post("/v2/authorize",json=body,headers=self.headers)
            self.assertEqual(q.status_code,200)
            self.assertEqual(q.json()["credits_remaining"],1)
            self.assertEqual(c.post("/v2/authorize",json=body,headers=self.headers).json(),q.json())
            self.assertEqual(c.get("/v2/balance",headers=self.headers).headers["cache-control"],"no-store")
            self.assertEqual(c.post("/v2/prepare",json={"x":"a"*33000},headers=self.headers).status_code,413)
            self.assertEqual(c.post("/v2/prepare",json=[],headers=self.headers).status_code,400)
            live=self.svc.issue_key("live",1)["key"]
            self.assertEqual(c.get("/v2/balance",headers={"Authorization":"Bearer "+live}).status_code,403)
