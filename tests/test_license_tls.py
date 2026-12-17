# SPDX-License-Identifier: AGPL-3.0-or-later
"""Optional actual process/network smoke test; loopback only, no printer."""
import importlib.util
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import urlopen

from printer_core.journal import JsonlJournal
from printer_core.transports import Simulator
from printer_license.client import HttpApi, LicensedClient, NetworkError
from printer_license.common import SandboxProfiles
from printer_license.service import LicenseService


@unittest.skipUnless(shutil.which("openssl") and importlib.util.find_spec("fastapi")
                     and importlib.util.find_spec("uvicorn"), "TLS smoke test requires openssl and .[server]")
class TLSLoopbackTest(unittest.TestCase):
    def test_real_https_server_and_client(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            cert, key, db=root/"server.crt", root/"server.key", root/"test.sqlite3"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-sha256","-days","1",
                            "-keyout",str(key),"-out",str(cert),"-subj","/CN=127.0.0.1",
                            "-addext","subjectAltName=IP:127.0.0.1",
                            "-addext","basicConstraints=critical,CA:FALSE",
                            "-addext","keyUsage=digitalSignature,keyEncipherment",
                            "-addext","extendedKeyUsage=serverAuth"],check=True,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            svc=LicenseService(db)
            token=svc.issue_key("sandbox",2)["key"]
            with socket.socket() as sock:
                try:
                    sock.bind(("127.0.0.1",0))
                except OSError:
                    self.skipTest("Local socket binding unavailable.")
                port=sock.getsockname()[1]
            url=f"https://127.0.0.1:{port}"
            process=subprocess.Popen([sys.executable,"-m","printer_license","--db",str(db),"serve",
                                      "--host","127.0.0.1","--port",str(port),
                                      "--certfile",str(cert),"--keyfile",str(key)],
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                for _ in range(50):
                    try:
                        with urlopen(url+"/health",context=ssl.create_default_context(cafile=str(cert)),timeout=1) as r:
                            self.assertEqual(r.status,200)
                            break
                    except OSError:
                        time.sleep(.1)
                else:
                    self.fail("TLS server did not start")
                with self.assertRaises(NetworkError):
                    HttpApi(url,token).request("GET","/v1/balance")
                api=HttpApi(url,token,ca_file=str(cert))
                self.assertEqual(api.request("GET","/v1/balance")["credits"],2)
                sim=Simulator("L3160",SandboxProfiles(),lab_mode=True)
                client=LicensedClient(api,sim,JsonlJournal(root/"journals"))
                result=client.reset("L3160",apply=True,confirm_serial=sim.identity.serial)
                self.assertEqual(result["state"],"memory_verified")
                self.assertTrue(result["reported"])
                self.assertEqual(result["credits_remaining"],1)
                self.assertEqual(api.request("GET","/v1/balance")["credits"],1)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
