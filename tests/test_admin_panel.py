# SPDX-License-Identifier: AGPL-3.0-or-later
import dataclasses
import re
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from printer_core.models import PrinterIdentity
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
        for path in ("/","/licenses","/operations","/complaints","/license/abcd"):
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
        self.assertIn("allegro:REKLAMACJA",self.client.get("/complaints").text)
        values={"action":"resolve","operation_id":a["operation_id"],"decision":"release","reason":"potwierdzony brak resetu","confirm":"yes"}
        r=self.action("/complaints",**values)
        self.assertIn("Plan może być jeszcze wykonywany",r.text)
        self.assertEqual(self.service.balance(lic["key"])["reserved_credits"],1)
        self.service.report(lic["key"],{"operation_id":a["operation_id"],"state":"interrupted","verified_changes":0,"observed":None})
        r=self.action("/complaints",**values)
        self.assertIn("Rozliczono rezerwację",r.text)
        self.assertEqual(self.service.balance(lic["key"])["credits_remaining"],2)
        self.assertNotIn("allegro:REKLAMACJA",self.client.get("/complaints").text)
        self.assertIn("Zwrócone",self.client.get("/operations?state=released").text)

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
