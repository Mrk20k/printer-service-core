# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gate tests use only fake PE files and mocked verification, never real downloads."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from download_site.app import Config, Verify, HOST, create_app, VERIFY_URL
from download_site.release import load_release

BASE="https://"+HOST
ORIGIN={"Origin":BASE}


def fake_release(directory):
    directory.mkdir(exist_ok=True)
    artifact=directory/"PaperReset-Setup-0.14.0-x64.exe"
    raw=b"MZ"+b"\x00"*58+(64).to_bytes(4,"little")+b"PE\0\0"+b"Test fixture, not an installer!"
    artifact.write_bytes(raw)
    manifest={"version":"0.14.0","file":artifact.name,"size":len(raw),
              "sha256":hashlib.sha256(raw).hexdigest(),"source_commit":"a"*40,
              "signed":False,"channel":"test"}
    (directory/"release.json").write_text(json.dumps(manifest),encoding="utf-8")
    return raw,manifest


class WebsiteTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory=Path(tmp.name)/"release"
        self.raw,self.manifest=fake_release(self.directory)
        self.config=Config("fake_sitekey_123","fake_secret_123",self.directory)
        self.verified=set()

        def verify(token):
            if token!="valid-token" or token in self.verified:
                return False
            self.verified.add(token)
            return True

        self.verify=Mock(side_effect=verify)
        self.client=TestClient(create_app(self.config,verifier=self.verify),base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)

    def test_page_contains_only_public_site_key_and_hash(self):
        r=self.client.get("/")
        self.assertEqual(r.status_code,200)
        self.assertIn(self.config.site_key,r.text)
        self.assertNotIn(self.config.secret,r.text)
        self.assertIn(self.manifest["sha256"],r.text)
        self.assertIn("Wersja testowa bez podpisu",r.text)
        self.assertIn("github.com/Mrk20k/printer-service-core/tree/"+"a"*40,r.text)
        self.assertIn("no-store",r.headers["cache-control"])
        self.assertIn("challenges.cloudflare.com",r.headers["content-security-policy"])

    def test_only_post_with_valid_token_downloads_and_replay_fails(self):
        for url in ("/download","/"+self.manifest["file"],"/release.json","/licenses","/v2/balance","/login"):
            self.assertIn(self.client.get(url).status_code,(404,405),url)
        self.assertEqual(self.client.post("/download",data={"cf-turnstile-response":"fake"},headers=ORIGIN).status_code,403)
        r=self.client.post("/download",data={"cf-turnstile-response":"valid-token"},headers=ORIGIN)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.content,self.raw)
        self.assertIn('attachment',r.headers["content-disposition"])
        self.assertIn(self.manifest["file"],r.headers["content-disposition"])
        self.assertEqual(r.headers["accept-ranges"],"none")
        self.assertIn("no-store",r.headers["cache-control"])
        self.assertEqual(self.client.post("/download",data={"cf-turnstile-response":"valid-token"},headers=ORIGIN).status_code,403)

    def test_cross_origin_invalid_body_and_wrong_host_blocked(self):
        self.assertEqual(self.client.post("/download",data={"cf-turnstile-response":"valid-token"}).status_code,403)
        self.assertEqual(self.client.post("/download",data={"cf-turnstile-response":"valid-token"},headers={"Origin":"https://other.invalid"}).status_code,403)
        self.assertEqual(self.client.post("/download",json={"token":"valid-token"},headers=ORIGIN).status_code,400)
        self.assertEqual(self.client.post("/download",data={"cf-turnstile-response":"a"*5000},headers=ORIGIN).status_code,413)
        self.assertEqual(self.client.post("/download",data={"other":"valid-token"},headers=ORIGIN).status_code,400)
        self.assertEqual(self.client.post("/download",data={"cf-turnstile-response":"valid-token"},headers={**ORIGIN,"Range":"bytes=0-8"}).status_code,400)
        self.assertEqual(self.client.get("/",headers={"Host":"api.papersreset.pl"}).status_code,421)
        self.verify.assert_not_called()

    def test_corrupt_release_and_missing_release_fail_closed(self):
        p=self.directory/self.manifest["file"]
        p.write_bytes(self.raw[:-1]+b"z")
        with self.assertRaises(ValueError):
            load_release(self.directory)
        with TestClient(create_app(self.config,verifier=self.verify),base_url=BASE) as http:
            self.assertIn("Instalator nie jest jeszcze dostępny",http.get("/").text)
            self.assertEqual(http.post("/download",data={"cf-turnstile-response":"valid-token"},headers=ORIGIN).status_code,503)

    def test_manifest_path_and_false_signing_rejected(self):
        for change in ({"file":"../fake.exe"},{"signed":True},{"channel":"production"},{"sha256":"not-a-digest"}):
            (self.directory/"release.json").write_text(json.dumps({**self.manifest,**change}),encoding="utf-8")
            with self.assertRaises(ValueError):
                load_release(self.directory)

    def test_siteverify_strict_host_action_and_success(self):
        verify=Verify("test-secret")
        for answer,wanted in [
            ({"success":True,"hostname":HOST,"action":"download"},True),
            ({"success":True,"hostname":"other.invalid","action":"download"},False),
            ({"success":True,"hostname":HOST,"action":"login"},False),
            ({"success":"true","hostname":HOST,"action":"download"},False),
            ({"success":False,"hostname":HOST,"action":"download"},False),
        ]:
            with patch.object(verify.opener,"open",return_value=io.BytesIO(json.dumps(answer).encode())) as open_:
                self.assertEqual(verify("test-token"),wanted)
                request=open_.call_args.args[0]
                self.assertEqual(request.full_url,VERIFY_URL)
                self.assertIn(b"secret=test-secret",request.data)
                self.assertIn(b"response=test-token",request.data)
                self.assertNotIn(b"remoteip",request.data)
        with patch.object(verify.opener,"open",side_effect=TimeoutError()):
            self.assertFalse(verify("test-token"))
        with patch.object(verify.opener,"open",return_value=io.BytesIO(b"bad json")):
            self.assertFalse(verify("test-token"))


if __name__=="__main__":
    unittest.main()
