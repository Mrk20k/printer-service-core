# SPDX-License-Identifier: AGPL-3.0-or-later
import contextlib
import dataclasses
import io
import json
from pathlib import Path
import tempfile
import unittest
from printer_core.cli import main
from printer_core.engine import ResetEngine
from printer_core.journal import JsonlJournal
from printer_core.models import PrinterIdentity, Profile, ServiceError
from printer_core.profiles import TomlProfiles
from printer_core.protocol import parse_identity, parse_read, parse_write, read_frame, write_frame
from printer_core.snmp import encode_get, decode_response, integer, tlv, oid_value, CTRL_OID
from printer_core.transports import Simulator

class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo=TomlProfiles()
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.journal=JsonlJournal(self.temp.name)

    def engine(self,model="L3150",fault=None):
        t=Simulator(model,self.repo,fault=fault)
        return t,ResetEngine(t,self.repo,self.journal)

    def execute(self,e,plan):
        return e.execute(plan,absorber_serviced=True,confirmed_serial="SIMULATED-0001")

    def test_profile_alias(self):
        a=self.repo.get(PrinterIdentity("L3250","x"))
        b=self.repo.get(PrinterIdentity("EPSON ET-2812 Series","x"))
        self.assertEqual(a.reset_values,b.reset_values)
        self.assertEqual(len(a.reset_values),14)
        self.assertTrue(a.completion_review)

    def test_unknown_profile(self):
        with self.assertRaises(ServiceError):self.repo.get(PrinterIdentity("Made-up","x"))
    def test_ambiguous_profile(self):
        with self.assertRaises(ServiceError):self.repo.get(PrinterIdentity("ME-300","x"))
    def test_other_brand(self):
        with self.assertRaises(ServiceError):self.repo.get(PrinterIdentity("L3150","x","Canon"))
    def test_plan_never_writes(self):
        t,e=self.engine(); plan=e.prepare("L3150")
        self.assertEqual(t.write_count,0);self.assertEqual(len(plan.changes),10)
        self.assertEqual(list(Path(self.temp.name).glob("*")),[])
    def test_known_models(self):
        for model,cells in (("L120",6),("L3150",10),("L3250",14),("ET-2812",14),("ET-2814",14),("C90",12)):
            with self.subTest(model=model):
                t,e=self.engine(model);plan=e.prepare(model)
                result=self.execute(e,plan)
                self.assertEqual(result.state,"memory_verified")
                self.assertEqual(len(plan.changes),cells)
                self.assertEqual(t.write_count,cells)
                self.assertTrue(all(t.memory[a]==v for a,_,v in plan.changes))
    def test_write_only_when_needed(self):
        t,e=self.engine()
        for a,v in t.profile.reset_values:t.memory[a]=v
        plan=e.prepare("L3150")
        self.assertEqual(self.execute(e,plan).verified_changes,0)
        self.assertEqual(t.write_count,0)
    def test_model_mismatch(self):
        t,e=self.engine()
        with self.assertRaises(ServiceError):e.prepare("L3250")
        self.assertEqual(t.write_count,0)
    def test_missing_service_confirmation(self):
        t,e=self.engine();plan=e.prepare("L3150")
        with self.assertRaises(ServiceError):
            e.execute(plan,absorber_serviced=False,confirmed_serial=t.identity.serial)
        self.assertEqual(t.write_count,0)
    def test_serial_mismatch(self):
        t,e=self.engine();plan=e.prepare("L3150")
        with self.assertRaises(ServiceError):
            e.execute(plan,absorber_serviced=True,confirmed_serial="wrong")
        self.assertEqual(t.write_count,0)
    def test_stale_plan(self):
        t,e=self.engine();plan=e.prepare("L3150")
        addr=plan.changes[0][0];t.memory[addr]+=1
        with self.assertRaises(ServiceError):self.execute(e,plan)
        self.assertEqual(t.write_count,0)
    def test_tampered_plan(self):
        t,e=self.engine();plan=e.prepare("L3150")
        a,b,v=plan.changes[0]
        bad=dataclasses.replace(plan,changes=((a,b,v^1),)+plan.changes[1:])
        with self.assertRaises(ServiceError):self.execute(e,bad)
        self.assertEqual(t.write_count,0)
    def test_unverified_completion_live_block(self):
        t,e=self.engine("L3250");t.simulated=False
        plan=e.prepare("L3250")
        with self.assertRaises(ServiceError):self.execute(e,plan)
        self.assertEqual(t.write_count,0)
    def test_read_error_no_write(self):
        t,e=self.engine(fault="read")
        with self.assertRaises(ServiceError):e.prepare("L3150")
        self.assertEqual(t.write_count,0)
    def test_ignored_write_detected(self):
        t,e=self.engine(fault="ignored");plan=e.prepare("L3150")
        result=self.execute(e,plan)
        self.assertEqual(result.state,"interrupted")
        self.assertEqual(t.write_count,2)
        events=[json.loads(line) for line in (Path(self.temp.name)/(plan.operation_id+".jsonl")).read_text().splitlines()]
        self.assertEqual(events[0]["event"],"prepared")
        self.assertEqual(events[-1]["event"],"interrupted")
        self.assertEqual(len(events[0]["changes"]),10)
    def test_disconnect_no_blind_retry(self):
        t,e=self.engine(fault="disconnect");plan=e.prepare("L3150")
        result=self.execute(e,plan)
        self.assertEqual(result.state,"interrupted")
        self.assertEqual(t.write_count,2)
        self.assertEqual(result.verified_changes,1)
    def test_completion_extension_preserves_bits(self):
        class CustomRepo:
            def get(self, identity):
                base = TomlProfiles().get(identity)
                return dataclasses.replace(base, completion_review=False,
                    completion_masks=((0x100,0xFE),))
        repo=CustomRepo()
        t=Simulator("L3250",repo)
        e=ResetEngine(t,repo,self.journal)
        t.memory[0x100]=0b10100111
        plan=e.prepare("L3250")
        self.assertEqual(plan.changes[-1],(0x100,0b10100111,0b10100110))
        result=self.execute(e,plan)
        self.assertEqual(result.state,"memory_verified")
        self.assertEqual(t.memory[0x100],0b10100110)
        # Synthetic extension test only; do not infer a live printer procedure.

    def test_cli_defaults_to_read_only(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code=main(["reset","--model","L3150","--journal-dir",self.temp.name])
        self.assertEqual(code,0)
        self.assertIn("TRYB PLANU",out.getvalue())
        self.assertEqual(list(Path(self.temp.name).glob("*")),[])

    def test_journal_before_first_write(self):
        t,e=self.engine();plan=e.prepare("L3150")
        class BadJournal:
            def create(self,*args):raise OSError("disk full")
        e.journal=BadJournal()
        with self.assertRaises(OSError):self.execute(e,plan)
        self.assertEqual(t.write_count,0)
    def test_final_journal(self):
        t,e=self.engine();plan=e.prepare("L3150")
        self.execute(e,plan)
        lines=[json.loads(line) for line in (Path(self.temp.name)/(plan.operation_id+".jsonl")).read_text().splitlines()]
        self.assertEqual(lines[-1]["event"],"memory_verified")
        self.assertEqual(len([x for x in lines if x["event"]=="verified"]),10)

class ProtocolTests(unittest.TestCase):
    def setUp(self):self.p=TomlProfiles().get(PrinterIdentity("ET-2750","x"))
    def test_read_frame_matches_documentation(self):
        self.assertEqual(read_frame(self.p,48),bytes.fromhex("7c7c0700490841bea03000"))
    def test_write_frame_matches_documentation(self):
        self.assertEqual(write_frame(self.p,48,26),bytes.fromhex("7c7c1000490842bd2130001a4273626f756a6770"))
    def test_read_short_address(self):
        self.assertEqual(parse_read(b"\x01@BDC PS EE:18FF;\xff",24,1),255)
    def test_read_long_address(self):
        self.assertEqual(parse_read(b"\x01@BDC PS EE:0032AC;\xff",50,2),172)
    def test_read_wrong_address(self):
        with self.assertRaises(ServiceError):parse_read(b"EE:0033AC;",50,2)
    def test_write_denied(self):
        with self.assertRaises(ServiceError):parse_write(b"NA;")
    def test_identity(self):
        i=parse_identity(b"@EJL ID MFG:EPSON;MDL:L3150 Series;SN:TEST123;")
        self.assertEqual(i.serial,"TEST123")
        self.assertEqual(i.model,"L3150 Series")

class SnmpTests(unittest.TestCase):
    def response(self, rid=123, error=0, oid=CTRL_OID, community=b"public"):
        return tlv(48, integer(0)+tlv(4,community)+tlv(162,integer(rid)+integer(error)+integer(0)+tlv(48,tlv(48,tlv(6,oid_value(oid))+tlv(4,b"test")))))
    def test_get_encoding(self):
        packet=encode_get((1,3,6,1,2,1,1,1,0),b"public",1)
        self.assertEqual(packet.hex(),"302602010004067075626c6963a019020101020100020100300e300c06082b060102010101000500")
    def test_long_oid_arcs(self):
        self.assertEqual(oid_value((1,3,6,1,4,1,1248)).hex(),"2b060104018960")
    def test_response(self):
        self.assertEqual(decode_response(self.response(),CTRL_OID,b"public",123),b"test")
    def test_request_id(self):
        with self.assertRaises(ServiceError):decode_response(self.response(rid=124),CTRL_OID,b"public",123)
    def test_bad_oid(self):
        with self.assertRaises(ServiceError):decode_response(self.response(oid=(1,3)),CTRL_OID,b"public",123)
    def test_bad_community(self):
        with self.assertRaises(ServiceError):decode_response(self.response(community=b"other"),CTRL_OID,b"public",123)
    def test_snmp_error(self):
        with self.assertRaises(ServiceError):decode_response(self.response(error=2),CTRL_OID,b"public",123)
    def test_truncated(self):
        with self.assertRaises(ServiceError):decode_response(self.response()[:-1],CTRL_OID,b"public",123)

if __name__=="__main__":
    unittest.main()
