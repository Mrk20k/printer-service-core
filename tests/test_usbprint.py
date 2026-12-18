# SPDX-License-Identifier: AGPL-3.0-or-later
"""USBPRINT regression; no real hardware, including on Windows CI."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from printer_core.models import ServiceError, PrinterIdentity
from printer_core.protocol import command, read_frame, write_frame
from printer_core.profiles import TomlProfiles
from printer_core.status import HEADER
from printer_core.usb_print import (Interface, UsbPrintPipe, UsbPrintTransport,
                                    NativeError, D4_ENTER_REPLY, _model)
from printer_license.diagnostic_trace import Trace, validate
from printer_license.common import ApiError, MAX_BODY, canonical
from printer_license.desktop import DesktopController, Settings
from printer_license.discovery import discover_usbprint, discover_usb, preferred_device, Device
from printer_license.client import LicensedClient
from reinkpy.d4 import D4Link

PATH = r"\\?\USB#VID_04B8&PID_0885&MI_01#7&TEST&0&0001#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"
USB_ID = b"MFG:EPSON;CMD:ESCPL2,BDC,D4,D4PX,ESCPR1;MDL:Epson Stylus SX235;CLS:PRINTER;"
SERIAL = b"TEST123456"
ST2_PAYLOAD = b"\x01\x01\x04\x40"+bytes([len(SERIAL)])+SERIAL
ST2 = HEADER + len(ST2_PAYLOAD).to_bytes(2,"little") + ST2_PAYLOAD


class FakeNative:
    """Respond with D4 rev 0x20 packets, fragmented across native reads."""
    def __init__(self, path, *, fail=None, identity=USB_ID, di_serial=SERIAL,
                 duplicate_ids=0, status_reply=ST2, empty_before_reads=0,
                 initial_credit=0, credit_result=0, credit_grant=1):
        self.path=path
        self.fail=fail
        self.identity=identity
        self.di_serial=di_serial
        self.duplicate_ids=duplicate_ids
        self.status_reply=status_reply
        self.empty_before_reads=empty_before_reads
        self.empty_reads_remaining=empty_before_reads
        self.initial_credit=initial_credit
        self.credit_result=credit_result
        self.credit_grant=credit_grant
        self.last_di=None
        self.rx=b""
        self.tx=[]
        self.closed=False
    def close(self):
        self.closed=True
    def transfer(self, operation, data, timeout=2500):
        if self.fail == operation:
            raise NativeError(operation, 1460)
        if operation=="ieee1284":
            return (len(self.identity)+2).to_bytes(2,"big")+self.identity+b"\0"
        if operation=="read":
            if self.empty_reads_remaining:
                self.empty_reads_remaining-=1
                return b""
            result,self.rx=self.rx[:3],self.rx[3:]  # fragmented headers and payloads
            return result
        assert operation=="write"
        self.tx.append(data)
        if data.startswith(b"\0\0\0\x1b"):
            self.rx += D4_ENTER_REPLY
            return len(data)
        header, payload = D4Link.protocol.decode(data)
        if header.cid==(0,0):
            opcode=payload[0]
            response={
                0:b"\x80\x00\x20",
                1:b"\x81\x00\x02\x02\x01\x00\x01\x00\x00\x00"+self.initial_credit.to_bytes(2,"big"),
                2:b"\x82\x00\x02\x02",
                4:bytes([0x84,self.credit_result,2,2])+self.credit_grant.to_bytes(2,"big"),
                8:b"\x88\x00",
            }[opcode]
            if self.fail=="init" and opcode==0:
                response=b"\x80\x03\x20"
        else:
            assert header.cid==(2,2)
            if payload==command(b"di",b"\x01"):
                response=b"@EJL ID\r\n"+self.identity
                if self.di_serial:
                    response+=b"SN:"+self.di_serial+b";"
                self.last_di=response
            elif payload==command(b"st",b"\x01"):
                for _ in range(self.duplicate_ids):
                    self.rx+=D4Link.protocol.encode(self.last_di,*header.cid,credit=1)
                response=self.status_reply
                if response is None:
                    return len(data)
            elif payload[:2]==b"||" and payload[6]==65:
                address=int.from_bytes(payload[9:],"little")
                response=f"@BDC PS EE:{address:04X}22;".encode()
            else:
                raise AssertionError("Unexpected hardware write")
        self.rx+=D4Link.protocol.encode(response,*header.cid,credit=1)
        return len(data)


class TransportTests(unittest.TestCase):
    def make(self, *, fail=None, path=PATH, identity=USB_ID, di_serial=SERIAL, trace=None, **options):
        trace=trace or Trace("usb")
        native=FakeNative(path,fail=fail,identity=identity,di_serial=di_serial,**options)
        pipe_factory=lambda i,t:UsbPrintPipe(i,t,open_native=lambda p:native)
        return native,trace,lambda i,t:UsbPrintTransport(i,t,pipe_factory=pipe_factory)

    def test_exact_interface_filter_and_alias(self):
        i=Interface.from_path(PATH)
        self.assertEqual((i.pid,i.mi),("0885","01"))
        self.assertIsNone(Interface.from_path(PATH.replace("04B8","1234")))
        self.assertIsNone(Interface.from_path(PATH.replace("28d78fad","f2f40381")))
        self.assertEqual(_model("0885","Epson Stylus SX235"),"SX235W")
        self.assertEqual(_model("1157","Epson Stylus SX235"),"STYLUS SX235")

    def test_full_d4_read_and_exit(self):
        native,trace,factory=self.make()
        t=factory(Interface.from_path(PATH),trace)
        id1=t.identify()
        self.assertEqual(id1,PrinterIdentity("SX235W",SERIAL.decode()))
        p=TomlProfiles().get(id1)
        self.assertIn(b"EE:",t.exchange(read_frame(p,p.reset_values[0][0])))
        count=len(native.tx)
        for frame in (write_frame(p,p.reset_values[0][0],0),command(b"rw",b"\x01"),b"garbage"):
            with self.assertRaisesRegex(ServiceError,"odczytu"):
                t.exchange(frame)
        self.assertEqual(count,len(native.tx))
        self.assertEqual(t.exchange(command(b"st",b"\x01")),ST2)
        t.close()
        self.assertTrue(native.closed)
        self.assertEqual([e["stage"] for e in trace.usbprint_events][-2:],["channel_close","d4_exit"])
        self.assertNotIn(PATH,json.dumps(trace.body()))
        validate(trace.body(reason="usbprint_read"))

    def test_initial_credit_is_used_without_request(self):
        native,trace,factory=self.make(initial_credit=1,credit_result=0x0e,credit_grant=0)
        t=factory(Interface.from_path(PATH),trace)
        self.assertEqual(t.identify().serial,SERIAL.decode())
        t.close()
        # OpenChannel asks for one outstanding credit (not zero).
        frames=[p for p in trace.usbprint_frames if p["control"]]
        self.assertTrue(any(f["direction"]=="tx" and f["control"]=="010202010001000001" for f in frames))
        self.assertFalse(any(f["direction"]=="tx" and f["control"].startswith("04") for f in frames))
        self.assertTrue(any(f["direction"]=="rx" and f["control"].startswith("81")
                            and f["control"].endswith("0001") for f in frames))
        self.assertTrue(all(f["control"] is None for f in trace.usbprint_frames
                            if f["header"][:4]=="0202"))
        validate(trace.body(reason="usbprint_probe"))

    def test_request_one_credit_before_sending(self):
        native,trace,factory=self.make()
        t=factory(Interface.from_path(PATH),trace)
        self.assertEqual(t.identify().serial,SERIAL.decode())
        t.close()
        self.assertTrue(any(f["direction"]=="tx" and f["control"]=="0402020001"
                            for f in trace.usbprint_frames))

    def test_refused_or_zero_credit_does_not_send_identity(self):
        for result,grant in ((0x0e,0),(0,0),(0x0e,1)):
            with self.subTest(result=result,grant=grant):
                native,trace,factory=self.make(credit_result=result,credit_grant=grant)
                t=factory(Interface.from_path(PATH),trace)
                with self.assertRaises(ServiceError):
                    t.identify()
                t.close()
                self.assertFalse(any(p[6:]==command(b"di",b"\x01") for p in native.tx))
                self.assertTrue(native.closed)
                self.assertTrue(any(f["direction"]=="rx" and f["control"]
                                    and f["control"].startswith("84") for f in trace.usbprint_frames))
                validate(trace.body(reason="usbprint_probe"))

    def test_frame_trace_does_not_record_data_channel_payload(self):
        trace=Trace("usb")
        trace.usbprint("identify","ok",pid="0885",mi="01")
        payload=b"private-print-job-or-serial"
        trace.usbprint_frame("identify","rx",D4Link.protocol.encode(payload,2,2))
        body=trace.body(reason="usbprint_probe")
        self.assertEqual(body["usbprint_frames"][0]["control"],None)
        self.assertNotIn(payload.hex(),json.dumps(body))
        validate(body)
        for change in ({"control":"8800"},{"header":"bad"},{"direction":"bad"},{"extra":"bad"}):
            bad={**body,"usbprint_frames":[{**body["usbprint_frames"][0],**change}]}
            with self.assertRaises(ApiError):
                validate(bad)
        self.assertEqual(trace.usbprint_frames[0]["header"][:4],"0202")

    def test_frame_trace_stays_within_report_limit(self):
        trace=Trace("usb")
        for _ in range(68):
            trace.capture("status",b"x"*118)
        for _ in range(64):
            trace.usbprint("channel_open","error",pid="0885",mi="01",winerror=0xffffffff)
            trace.usbprint_frame("channel_open","rx",D4Link.protocol.encode(bytes.fromhex("810002020100010000000001")))
        body=trace.body(reason="usbprint_probe")
        self.assertLessEqual(len(canonical(body).encode()),MAX_BODY)
        self.assertGreater(body["omitted"],0)
        self.assertEqual(len(body["responses"]),68)
        validate(body)

    def test_missing_di_serial_read_st2(self):
        native,trace,factory=self.make(di_serial=b"")
        t=factory(Interface.from_path(PATH),trace)
        self.assertEqual(t.identify().serial,SERIAL.decode())
        self.assertTrue(any(x["kind"]=="status" for x in trace.samples))
        t.close()

    def test_sx235_duplicate_identity_then_status(self):
        # The real 0.15.0 report contained identical @EJL ID replies for di
        # and st. Simulate a later correct ST2 without resending the request.
        native,trace,factory=self.make(di_serial=b"",duplicate_ids=2)
        t=factory(Interface.from_path(PATH),trace)
        self.assertEqual(t.identify().serial,SERIAL.decode())
        samples=[bytes.fromhex(x["hex"]) for x in trace.samples if x["kind"]=="status"]
        self.assertEqual(samples,[native.last_di,native.last_di,ST2])
        self.assertEqual([e["result"] for e in trace.usbprint_events if e["stage"]=="status"],
                         ["error","error","ok"])
        self.assertEqual(sum(p[6:]==command(b"st",b"\x01") for p in native.tx),1)
        t.close()
        validate(trace.body(reason="usbprint_probe"))

    def test_duplicate_only_never_invents_serial_or_status(self):
        for duplicates in (1,4):
            with self.subTest(duplicates=duplicates):
                native,trace,factory=self.make(di_serial=b"",duplicate_ids=duplicates,status_reply=None)
                t=factory(Interface.from_path(PATH),trace)
                with self.assertRaises(ServiceError):
                    t.identify()
                t.close()
                self.assertTrue(native.closed)
                self.assertTrue(all(e["result"]=="error" for e in trace.usbprint_events
                                    if e["stage"]=="status"))
                self.assertIsNone(trace.device)
                self.assertEqual(sum(p[6:]==command(b"st",b"\x01") for p in native.tx),1)
                validate(trace.body(reason="usbprint_probe"))

    def test_unrelated_response_is_never_accepted_as_status(self):
        native,trace,factory=self.make(di_serial=b"",status_reply=b"@BDC INVALID")
        t=factory(Interface.from_path(PATH),trace)
        with self.assertRaises(ServiceError):
            t.identify()
        self.assertTrue(any(x["kind"]=="status" and bytes.fromhex(x["hex"])==b"@BDC INVALID"
                            for x in trace.samples))
        t.close()

    def test_successful_empty_read_is_bounded(self):
        native,trace,factory=self.make(empty_before_reads=2)
        t=factory(Interface.from_path(PATH),trace)
        self.assertEqual(t.identify().serial,SERIAL.decode())
        t.close()
        native,trace,factory=self.make(empty_before_reads=4)
        with self.assertRaises(ServiceError):
            factory(Interface.from_path(PATH),trace)
        self.assertTrue(native.closed)
        self.assertEqual(len(native.tx),1)

    def test_unsupported_pid_gets_id_but_no_d4(self):
        path=PATH.replace("0885","9999")
        native,trace,factory=self.make(path=path)
        with self.assertRaises(ServiceError):
            factory(Interface.from_path(path),trace)
        self.assertTrue(native.closed)
        self.assertEqual(native.tx,[])
        self.assertTrue(any(x["result"]=="unsupported" for x in trace.usbprint_events))

    def test_failed_open_handshake_and_no_retry(self):
        for fail in ("ieee1284","read","write","init"):
            with self.subTest(fail=fail):
                native,trace,factory=self.make(fail=fail)
                with self.assertRaises(ServiceError):
                    factory(Interface.from_path(PATH),trace)
                self.assertTrue(native.closed)
                self.assertTrue(any(x["result"]=="error" for x in trace.usbprint_events))
                self.assertLessEqual(len(native.tx),2)

    def test_discovery_only_with_trace_and_independent_libusb(self):
        native,trace,factory=self.make()
        found=discover_usbprint(trace,enumerate_interfaces=lambda:(Interface.from_path(PATH),),
                                transport_class=factory)
        self.assertEqual(len(found),1)
        self.assertEqual(found[0].usbprint_path,PATH)
        mock=Mock()
        mock.list_devices.side_effect=ServiceError("libusb failed")
        with patch("printer_license.discovery.sys.platform","win32"),patch(
            "printer_license.discovery.discover_usbprint",return_value=found) as d:
            self.assertEqual(discover_usb(transport_class=mock,trace=trace),found)
            d.assert_called_once_with(trace)
            with self.assertRaises(ServiceError):
                discover_usb(transport_class=mock)
            d.assert_called_once()
        ordinary=Device("usb",found[0].identity,usb_index=1)
        self.assertEqual(preferred_device((found[0],ordinary)),ordinary)

    def test_metadata_strict_and_legacy_compatible(self):
        trace=Trace("usb")
        validate(trace.body())
        trace.usbprint("open","error",pid="0885",mi="01",winerror=5)
        body=trace.body(reason="usbprint_probe")
        validate(body)
        for patch_fields in ({"pid":"username"}, {"winerror":True},{"stage":"path"},{"mi":"00","path":PATH}):
            bad={**body,"usbprint_events":[{**body["usbprint_events"][0],**patch_fields}]}
            with self.assertRaises(ApiError):
                validate(bad)

    def test_server_end_to_end_and_close_report(self):
        from printer_license.service import LicenseService
        from test_license import DirectApi
        with tempfile.TemporaryDirectory() as tmp:
            server=LicenseService(Path(tmp)/"db.sqlite3",allow_live=True)
            server.catalog.add("SX235W")
            key=server.issue_key("diagnostic",0)["key"]
            api=DirectApi(server,key)
            native,_,factory=self.make(di_serial=b"")
            settings=Settings("https://example.invalid",key,"usb",model="SX235W",usbprint_path=PATH)
            controller=DesktopController(Path(tmp)/"journals",api_factory=lambda *a,**kw:api)
            with patch("printer_core.usb_print.interfaces",return_value=(Interface.from_path(PATH),)),patch(
                "printer_core.usb_print.UsbPrintTransport",side_effect=factory),patch.object(
                server,"authorize",side_effect=AssertionError("Unexpected authorize")):
                result=controller.diagnose(settings,expected_serial=SERIAL.decode())
            self.assertTrue(result["reported"])
            self.assertGreater(result["changed_count"],0)
            self.assertFalse(result["profile_tested"])
            self.assertFalse(result["reset_available"])
            self.assertEqual(result["diagnostic_delivery"],"sent")
            self.assertTrue(native.closed)
            with server._tx() as db:
                row,=db.execute("SELECT payload FROM diagnostic_failures").fetchall()
                report=json.loads(row[0])
                self.assertEqual(report["device"]["model"],"SX235W")
                self.assertEqual(report["usbprint_events"][-1]["stage"],"d4_exit")
                self.assertTrue(report["usbprint_frames"])
                self.assertTrue(any(f["direction"]=="rx" and f["control"]=="8800"
                                    for f in report["usbprint_frames"]))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT public_enabled FROM printer_models WHERE model='SX235W'").fetchone()[0],0)
            self.assertNotIn(PATH,json.dumps(report))
            self.assertEqual(server.balance(key)["spent_credits"],0)

    def test_bad_path_does_not_authorize_live(self):
        api=Mock(key="PSC-L-"+"x"*43,secure=True)
        native,trace,factory=self.make()
        t=factory(Interface.from_path(PATH),trace)
        client=LicensedClient(api,t,None)
        with self.assertRaisesRegex(ServiceError,"diagnostyce"):
            client.reset("SX235W",apply=True)
        api.request.assert_not_called()
        t.close()

    def test_live_cannot_open_experimental_path(self):
        s=Settings("https://example.invalid","PSC-L-"+("x"*43),"usb",usbprint_path=PATH)
        with self.assertRaisesRegex(ServiceError,"diagnostyce"):
            DesktopController._transport(s)
        c=DesktopController(api_factory=lambda *a,**k:Mock(secure=True),transport_factory=Mock())
        with self.assertRaisesRegex(ServiceError,"diagnostyce"):
            with c._client(s):
                self.fail("Opened experimental LIVE path")
        c.transport_factory.assert_not_called()


if __name__=="__main__":
    unittest.main()
