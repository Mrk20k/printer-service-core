# SPDX-License-Identifier: AGPL-3.0-or-later
import dataclasses
import re
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from printer_core.models import PrinterIdentity, ServiceError
from printer_license.common import ApiError
from printer_license.backup import snapshot
import sqlite3
import contextlib
from printer_license.admin import create_app, password_record, COOKIE
from printer_license.service import LicenseService


class AdminTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = "a local test password 2026"
        cls.record = password_record(cls.password)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 100000
        self.service = LicenseService(Path(tmp.name)/"test.sqlite3",allow_live=True,clock=lambda:self.now)
        self.client = TestClient(create_app(self.service,self.record,clock=lambda:self.now),
                                 base_url="http://127.0.0.1:8765",follow_redirects=False)
        self.addCleanup(self.client.close)

    @staticmethod
    def token(response):
        return re.search(r'name="csrf" value="([^"]+)"',response.text)[1]

    def login(self):
        r=self.client.get("/login")
        self.assertIn("HttpOnly",r.headers["set-cookie"])
        self.assertIn("SameSite=strict",r.headers["set-cookie"])
        previous=self.client.cookies.get(COOKIE)
        r=self.client.post("/login",data={"csrf":self.token(r),"password":self.password},
                           headers={"Origin":"http://127.0.0.1:8765","Sec-Fetch-Site":"same-origin"})
        self.assertEqual(r.status_code,303)
        self.assertNotEqual(previous,self.client.cookies.get(COOKIE))
        return self.client.get("/")

    def action(self, page="/licenses", **values):
        csrf=self.token(self.client.get(page))
        return self.client.post("/action",data={"csrf":csrf,**values},
                                headers={"Origin":"http://127.0.0.1:8765","Sec-Fetch-Site":"same-origin"})

    def test_auth_csrf_host_and_headers(self):
        for path in ("/","/licenses","/operations","/complaints","/reservations","/printers","/license/abcd"):
            self.assertEqual(self.client.get(path).headers["location"],"/login")
        self.assertEqual(self.client.post("/action",data={"action":"issue"}).status_code,303)
        self.assertEqual(self.client.get("/login",headers={"host":"example.com"}).status_code,403)
        self.assertEqual(self.client.get("/docs").status_code,404)
        r=self.login()
        self.assertIn("no-store",r.headers["cache-control"])
        self.assertIn("frame-ancestors 'none'",r.headers["content-security-policy"])
        i={"action":"issue","kind":"live","credits":"1","csrf":"nie"}
        self.assertEqual(self.client.post("/action",data=i).status_code,403)
        i["csrf"]=self.token(r)
        self.assertEqual(self.client.post("/action",data=i,headers={"origin":"http://evil.example"}).status_code,403)
        self.assertEqual(self.service.list_keys(),[])
        self.assertEqual(self.client.get("/style.css").status_code,200)
        self.assertEqual(self.client.get("/admin.js").status_code,200)

    def test_browser_form_origin_referrer_policy_regression(self):
        for host in ("127.0.0.1:8765", "localhost:8765"):
            with self.subTest(host=host), TestClient(
                    create_app(self.service,self.record,clock=lambda:self.now),
                    base_url="http://"+host,follow_redirects=False) as browser:
                page=browser.get("/login")
                # no-referrer caused Chromium's native POST to carry Origin: null.
                self.assertEqual(page.headers["Referrer-Policy"],"same-origin")
                payload={"csrf":self.token(page),"password":self.password}
                for origin in ("null","http://evil.example","http://"+host+":1234"):
                    rejected=browser.post("/login",data=payload,headers={"Origin":origin})
                    self.assertEqual(rejected.status_code,403)
                headers={"Origin":"http://"+host,"Sec-Fetch-Site":"same-origin",
                         "Referer":"http://"+host+"/login"}
                logged=browser.post("/login",data=payload,headers=headers)
                self.assertEqual(logged.status_code,303)
                page=browser.get("/licenses")
                self.assertEqual(page.headers["Referrer-Policy"],"same-origin")
                issue={"csrf":self.token(page),"action":"issue","kind":"sandbox","credits":"1"}
                self.assertEqual(browser.post("/action",data=issue,headers={"Origin":"null"}).status_code,403)
                self.assertEqual(browser.post("/action",data=issue,headers=headers).status_code,200)
        self.assertEqual(len(self.service.list_keys()),2)

    def test_issue_once_duplicate_order_search_and_no_key_in_history(self):
        self.login()
        token=self.token(self.client.get("/licenses"))
        payload={"csrf":token,"action":"issue","kind":"live","credits":"2","order_ref":"allegro:TEST123","label":"<script>alert(1)</script>"}
        r=self.client.post("/action",data=payload)
        self.assertEqual(r.status_code,200)
        key=re.search(r'PSC-L-[A-Za-z0-9_-]{43}',r.text)[0]
        self.assertEqual(self.service.balance(key)["credits_remaining"],2)
        self.assertNotIn("<script>alert(1)</script>",r.text)
        detail=self.client.get("/license/"+self.service.list_keys()[0]["id"]).text
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;",detail)
        self.assertEqual(self.client.post("/action",data=payload).status_code,403)
        self.assertNotIn(key,self.client.get("/licenses?q=TEST123").text)
        self.assertIn("allegro:TEST123",self.client.get("/licenses?q=TEST123").text)
        self.assertNotIn("allegro:TEST123",self.client.get("/licenses?q=no-match").text)
        self.assertNotIn(key, self.service.db.read_bytes().decode("latin-1"))
        payload.pop("csrf")
        duplicate=self.action(**payload)
        self.assertIn("Zamówienie ma już kod",duplicate.text)
        self.assertEqual(len(self.service.list_keys()),1)

    def test_printer_catalog_private_actions_and_one_time_key(self):
        self.login()
        page=self.client.get("/printers").text
        self.assertIn("Epson L3160",page)
        for label in ("Dodana","Testowana","Przetestowana"):
            self.assertIn(f">{label}<",page)
        self.assertNotIn("Wymaga ponownego testu",page)
        self.assertNotIn(">Zweryfikowana<",page)
        self.assertIn("Epson L3160",self.client.get("/printers?state=verified").text)
        r=self.action("/printers",action="printer_add",model="Epson L3150 Series",note="<script>alert(1)</script>")
        self.assertIn("Epson L3150",r.text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;",r.text)
        self.assertNotIn("<script>alert(1)</script>",r.text)
        r=self.action("/printers",action="printer_enable",model="L3150",confirm="yes")
        self.assertIn("nie ma aktualnego potwierdzenia",r.text)
        r=self.action("/printers",action="printer_pilot",model="L3150",serial="TEST000001",confirm="yes")
        self.assertIn("Kod testu fizycznego",r.text)
        self.assertIn("Epson L3150",self.client.get("/printers?state=pilot").text)
        self.assertNotIn("Epson L3150",self.client.get("/printers?state=added").text)
        key=re.search(r'PSC-L-[A-Za-z0-9_-]{43}',r.text)[0]
        self.assertNotIn(key,self.client.get("/printers").text)
        self.assertEqual(self.service.balance(key)["credits_remaining"],1)
        r=self.action("/printers",action="printer_cancel",model="L3150",confirm="yes")
        self.assertIn("Anulowano test",r.text)
        self.assertIn("Epson L3150",self.client.get("/printers?state=added").text)
        with self.assertRaises(ApiError):
            self.service.balance(key)
        from printer_license.api import create_app as api
        with TestClient(api(self.service)) as public:
            self.assertEqual(public.get("/printers").status_code,404)

    def test_issue_diagnostic_and_revoke_without_customer_order(self):
        self.login()
        self.assertIn("Wystaw klucz diagnostyczny",self.client.get("/licenses").text)
        response=self.action(action="issue_diagnostic",label="read-only")
        key=re.search(r'PSC-D-[A-Za-z0-9_-]{43}',response.text)[0]
        record=self.service.balance(key)
        self.assertEqual(record["kind"],"diagnostic")
        self.assertEqual(record["credits"],0)
        listing=self.client.get("/licenses?kind=diagnostic&state=active").text
        self.assertIn("read-only",listing)
        self.assertNotIn(key,listing)
        self.assertNotIn("read-only",self.client.get("/licenses?kind=live").text)
        detail="/license/"+record["license_id"]
        self.assertNotIn("Zgłoś zwrot",self.client.get(detail).text)
        self.assertNotIn("Doładuj licencję",self.client.get(detail).text)
        self.action(detail,action="revoke",license_id=record["license_id"],confirm="yes")
        with self.assertRaises(ApiError):
            self.service.balance(key)

    def test_topup_and_revoke(self):
        key=self.service.issue_key("sandbox",1)
        self.login()
        path="/license/"+key["license_id"]
        self.assertIn("Doładuj licencję",self.client.get(path).text)
        self.action(path,action="topup",license_id=key["license_id"],credits="3")
        self.assertEqual(self.service.balance(key["key"])["credits_remaining"],4)
        self.action(path,action="revoke",license_id=key["license_id"])
        self.assertEqual(self.service.list_keys()[0]["active"],1)
        self.action(path,action="revoke",license_id=key["license_id"],confirm="yes")
        self.assertEqual(self.service.list_keys()[0]["active"],0)
        self.assertIn("manual_topup",self.client.get(path).text)

    def test_reclamation_release_and_active_plan_protection(self):
        lic=self.service.issue_key("live",2,order_ref="allegro:REKLAMACJA")
        ident=PrinterIdentity("L3160 Series","54455354303030303031",firmware=None)
        p=self.service.prepare(lic["key"],{"request_id":uuid4().hex,"mode":"live","device":dataclasses.asdict(ident)})
        a=self.service.authorize(lic["key"],{"operation_id":p["operation_id"],"confirm_serial":ident.serial,
             "absorber_serviced":True,"observed":[{"address":x["address"],"value":x["target"]^1} for x in p["steps"]]})
        self.login()
        page=self.client.get("/reservations").text
        self.assertIn("<h1>Nieudane resety</h1>",page)
        self.assertNotIn("Rezerwacje resetów",page)
        self.assertIn("allegro:REKLAMACJA",page)
        values={"action":"resolve","operation_id":a["operation_id"],"decision":"release","reason":"potwierdzony brak resetu","confirm":"yes"}
        r=self.action("/reservations",**values)
        self.assertIn("Plan może być jeszcze wykonywany",r.text)
        self.assertEqual(self.service.balance(lic["key"])["reserved_credits"],1)
        self.service.report(lic["key"],{"operation_id":a["operation_id"],"state":"interrupted","verified_changes":0,"observed":None})
        r=self.action("/reservations",**values)
        self.assertIn("Rozliczono rezerwację",r.text)
        self.assertEqual(self.service.balance(lic["key"])["credits_remaining"],2)
        self.assertNotIn("allegro:REKLAMACJA",self.client.get("/reservations").text)
        self.assertIn("Zwrócone",self.client.get("/operations?state=released").text)

    def _authorize_sandbox(self, lic):
        ident=PrinterIdentity("L3160 Series","SIMULATED-0001",firmware=None)
        p=self.service.prepare(lic["key"],{"request_id":uuid4().hex,"mode":"sandbox","device":dataclasses.asdict(ident)})
        return self.service.authorize(lic["key"],{"operation_id":p["operation_id"],"confirm_serial":ident.serial,
                 "absorber_serviced":True,"observed":[{"address":x["address"],"value":x["target"]^1} for x in p["steps"]]})

    def test_status_uses_settled_credits_not_held(self):
        lic=self.service.issue_key("sandbox",1,order_ref="allegro:STATUS")
        self.login()
        self.assertIn("allegro:STATUS",self.client.get("/licenses?state=active").text)
        a=self._authorize_sandbox(lic)
        self.assertIn("allegro:STATUS",self.client.get("/licenses?state=active").text)
        self.assertNotIn("allegro:STATUS",self.client.get("/licenses?state=realized").text)
        self.service.report(lic["key"],{"operation_id":a["operation_id"],"state":"memory_verified",
             "verified_changes":sum(x["write_frame"] is not None for x in a["steps"]),
             "observed":[{"address":x["address"],"value":x["after"]} for x in a["steps"]]})
        self.assertIn("allegro:STATUS",self.client.get("/licenses?state=realized").text)
        self.assertNotIn("allegro:STATUS",self.client.get("/licenses?state=active").text)
        self.service.topup(lic["license_id"],1)
        self.assertIn("allegro:STATUS",self.client.get("/licenses?state=active").text)
        self.service.revoke(lic["license_id"])
        self.assertIn("allegro:STATUS",self.client.get("/licenses?state=revoked").text)

    def test_return_flow_blocks_preserves_ledger_and_keeps_history(self):
        lic=self.service.issue_key("sandbox",2,order_ref="allegro:ZWROT")
        lid=lic["license_id"]
        other=self.service.issue_key("live",1,order_ref="allegro:INNA")
        path="/license/"+lid
        self.login()
        self.assertIn("Zgłoś zwrot",self.client.get(path).text)
        self.assertNotIn("allegro:ZWROT",self.client.get("/complaints").text)
        values={"action":"request_return","license_id":lid,"reason":"Klient zrezygnował <test>"}
        self.action(path,**values)
        self.assertEqual(self.service.balance(lic["key"])["credits_remaining"],2)
        r=self.action(path,**values,confirm="yes")
        self.assertIn("Dodano zgłoszenie zwrotu",r.text)
        self.assertIn("Klient zrezygnował &lt;test&gt;",r.text)
        self.assertIn("allegro:ZWROT",self.client.get("/complaints?state=pending").text)
        self.assertNotIn("allegro:ZWROT",self.client.get("/complaints?state=completed").text)
        self.assertIn("allegro:ZWROT",self.client.get("/licenses?state=return").text)
        self.assertNotIn("allegro:ZWROT",self.client.get("/licenses?state=revoked").text)
        self.assertNotIn("allegro:ZWROT",self.client.get("/licenses?state=active").text)
        self.assertNotIn("allegro:INNA",self.client.get("/complaints").text)
        self.assertNotIn("Doładuj licencję",self.client.get(path).text)
        with self.assertRaises(ApiError):
            self.service.balance(lic["key"])
        with self.assertRaises(ServiceError):
            self.service.topup(lid,1)
        with self.assertRaises(ApiError):
            self._authorize_sandbox(lic)
        duplicate=self.action(path,**values,confirm="yes")
        self.assertIn("ma już zgłoszenie",duplicate.text)
        # Completion is a bookkeeping action only, not a financial transaction.
        complete={"action":"complete_return","license_id":lid,"completion_note":"Potwierdzono zwrot"}
        self.action("/complaints",**complete)
        self.assertIn("allegro:ZWROT",self.client.get("/complaints?state=pending").text)
        self.action("/complaints",**complete,confirm="yes")
        self.assertNotIn("allegro:ZWROT",self.client.get("/complaints?state=pending").text)
        r=self.client.get("/complaints?state=completed")
        self.assertIn("allegro:ZWROT",r.text)
        self.assertIn("Potwierdzono zwrot",r.text)
        self.assertIn("allegro:ZWROT",self.client.get("/licenses?state=return").text)
        keys={x["id"]:x for x in self.service.list_keys()}
        self.assertEqual(keys[lid]["credits_remaining"],2)
        self.assertEqual(keys[lid]["active"],0)
        self.assertEqual(keys[other["license_id"]]["active"],1)
        with contextlib.closing(self.service._connect()) as db:
            rows=db.execute("SELECT delta,reason FROM ledger WHERE license_id=? ORDER BY id",(lid,)).fetchall()
            self.assertEqual([tuple(r) for r in rows],[(2,"issued_key"),(0,"return_requested"),(0,"return_completed")])
        copy=snapshot(self.service.db,self.service.db.with_name("backup.sqlite3"))
        with sqlite3.connect(copy) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],5)
            self.assertEqual(db.execute("SELECT state FROM admin_returns WHERE license_id=?",(lid,)).fetchone()[0],"completed")

    def test_return_of_exhausted_or_manually_inactive_license(self):
        exhausted=self.service.issue_key("sandbox",1,order_ref="allegro:USED")
        a=self._authorize_sandbox(exhausted)
        self.service.report(exhausted["key"],{"operation_id":a["operation_id"],"state":"memory_verified",
             "verified_changes":sum(x["write_frame"] is not None for x in a["steps"]),
             "observed":[{"address":x["address"],"value":x["after"]} for x in a["steps"]]})
        inactive=self.service.issue_key("live",1,order_ref="allegro:INACTIVE")
        self.service.revoke(inactive["license_id"])
        self.login()
        self.assertIn("allegro:USED",self.client.get("/licenses?state=realized").text)
        self.assertIn("allegro:INACTIVE",self.client.get("/licenses?state=revoked").text)
        for lic in (exhausted,inactive):
            path="/license/"+lic["license_id"]
            self.assertIn("Zgłoś zwrot",self.client.get(path).text)
            self.action(path,action="request_return",license_id=lic["license_id"],reason="Reklamacja",confirm="yes")
        r=self.client.get("/licenses?state=return")
        self.assertIn("allegro:USED",r.text)
        self.assertIn("allegro:INACTIVE",r.text)
        self.assertNotIn("allegro:USED",self.client.get("/licenses?state=realized").text)
        used=next(x for x in self.service.list_keys() if x["id"]==exhausted["license_id"])
        self.assertEqual((used["credits_remaining"],used["spent_credits"]),(0,1))

    def test_return_with_held_operation_does_not_change_reset_reservation(self):
        lic=self.service.issue_key("sandbox",2,order_ref="allegro:HELD")
        a=self._authorize_sandbox(lic)
        self.login()
        self.action("/license/"+lic["license_id"],action="request_return",license_id=lic["license_id"],
                    reason="Zwrot",confirm="yes")
        self.assertIn("allegro:HELD",self.client.get("/reservations").text)
        self.assertIn("allegro:HELD",self.client.get("/complaints").text)
        # The old, independent reset service can still record the result of an already authorized reset.
        r=self.service.report(lic["key"],{"operation_id":a["operation_id"],"state":"interrupted","verified_changes":0,"observed":None})
        self.assertEqual(r["billing_state"],"released")
        self.assertNotIn("allegro:HELD",self.client.get("/reservations").text)
        self.assertIn("allegro:HELD",self.client.get("/complaints").text)
        self.assertEqual(self.service.list_keys()[0]["credits_remaining"],2)

    def test_expiry_and_logout(self):
        r=self.login()
        self.now+=1800
        self.assertEqual(self.client.get("/").status_code,303)
        self.login()
        self.action("/",action="logout")
        self.assertEqual(self.client.get("/licenses").status_code,303)

    def test_password_rate_limit(self):
        for _ in range(5):
            token=self.token(self.client.get("/login"))
            r=self.client.post("/login",data={"csrf":token,"password":"bad"})
            self.assertEqual(r.status_code,401)
        token=self.token(self.client.get("/login"))
        self.assertEqual(self.client.post("/login",data={"csrf":token,"password":self.password}).status_code,429)
        self.now+=301
        self.login()
