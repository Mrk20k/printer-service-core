# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mock USB descriptors and real ReInkPy D4 handshake; no actual hardware writes."""
from collections import deque
from types import SimpleNamespace
import struct
import unittest
from unittest.mock import patch

from printer_core.models import ServiceError
from printer_core.protocol import command
from printer_core.transports import Simulator, UsbD4Transport
from printer_core.engine import ResetEngine
from printer_core.profiles import TomlProfiles
from printer_core.usb_win import (IN, OUT, INTERFACE, TIMEOUT_MS, windows_usb_pipes)
from reinkpy.d4 import D4Link

ID = b"@EJL ID\r\nMFG:EPSON;MDL:L3160 Series;SN:TEST123456;"
EJL = b"\x00\x00\x00\x1b\x01@EJL 1284.4\n@EJL\n@EJL\n"
EJL_REPLY = b"\x00\x00\x00\x08\x01\x00\xc5\x00"


class Interface(list):
    def __init__(self, number=2, cls=0xff, protocol=1, alt=0, endpoints=(OUT, IN)):
        super().__init__(SimpleNamespace(bEndpointAddress=address, bmAttributes=2,
                                         wMaxPacketSize=512) for address in endpoints)
        self.bInterfaceNumber = number
        self.bInterfaceClass = cls
        self.bInterfaceProtocol = protocol
        self.bAlternateSetting = alt


class FakeDevice:
    idVendor = 0x04b8
    idProduct = 0x1157
    bus = 1
    address = 2

    def __init__(self, interfaces=None):
        self.config = [Interface()] if interfaces is None else interfaces
        self.rx = deque()
        self.requests = []
        self.timeout_on_read = False
        self.short_write = False
        self.memory = Simulator('L3160', TomlProfiles())

    def __iter__(self):
        return iter([self.config])

    def write(self, ep, data, timeout):
        assert ep == OUT and timeout == TIMEOUT_MS
        self.requests.append(bytes(data))
        if self.short_write:
            return len(data)-1
        if data == EJL:
            self.rx.append(EJL_REPLY)
        else:
            hdr, body = D4Link.protocol.decode(data)
            if hdr.cid == (0, 0):
                code = body[0]
                if code == 0x00: reply = bytes((0x80, 0, 0x20))
                elif code == 0x01: reply = bytes([0x81])+struct.pack(">BBBHHHH", 0, 2, 2, 256, 256, 0, 1)
                elif code == 0x04: reply = bytes([0x84])+struct.pack(">BBBH", 0, body[1], body[2], 4)
                elif code == 0x02: reply = bytes((0x82, 0, 2, 2))
                elif code == 0x08: reply = bytes((0x88, 0))
                else: raise AssertionError(f"Unexpected D4 transaction {code}")
                self.rx.append(D4Link.protocol.encode(reply, 0, 0, credit=1))
            else:
                assert hdr.cid == (2, 2)
                if body == command(b"di", b"\x01"):
                    response = ID
                elif body == command(b"st", b"\x01"):
                    response = b"TEST-ST2"
                elif body.startswith(b"||") and body[6] == 65:
                    response = self.memory.exchange(body)
                else:
                    raise AssertionError("Unexpected printer command in read-only test")
                self.rx.append(D4Link.protocol.encode(response, 2, 2, credit=1))
        return len(data)

    def read(self, ep, size, timeout):
        assert ep == IN and size == 512 and timeout == TIMEOUT_MS
        if self.timeout_on_read:
            raise TimeoutError("Mock USB timeout")
        return list(self.rx.popleft())  # PyUSB returns an array, not bytes


class FakeUtil:
    def __init__(self):
        self.calls = []
        self.fail_claim = False

    def claim_interface(self, dev, index):
        self.calls.append(("claim", index))
        if self.fail_claim:
            raise OSError("Mock unavailable")

    def release_interface(self, dev, index):
        self.calls.append(("release", index))

    def dispose_resources(self, dev):
        self.calls.append(("dispose", None))


class WindowsUSBTests(unittest.TestCase):
    def setUp(self):
        self.dev = FakeDevice()
        self.util = FakeUtil()

    def pipes(self, *devices):
        return windows_usb_pipes(find=lambda: devices or [self.dev], util=self.util)

    def test_exact_descriptor_and_ignores_print_and_scan(self):
        d = FakeDevice([Interface(number=0, cls=0xff, protocol=0xff),
                        Interface(number=1, cls=7, protocol=2),
                        Interface()])
        assert self.pipes(d)[0].dev is d
        self.assertEqual(self.pipes(d)[0].packet_size, 512)
        self.assertEqual(self.util.calls, [])

    def test_rejects_wrong_pid_wrong_class_missing_endpoints_ambiguous(self):
        other = FakeDevice()
        other.idProduct = 0xffff
        for d in (other, FakeDevice([Interface(cls=7)]),
                  FakeDevice([Interface(endpoints=(IN,))]),
                  FakeDevice([Interface(), Interface()]),
                  FakeDevice([Interface(alt=1)])):
            self.assertEqual(self.pipes(d), [])

    def test_real_d4_identity_status_and_exit_through_mock(self):
        with patch.object(UsbD4Transport, "_devices", return_value=self.pipes()):
            transport = UsbD4Transport(0)
            try:
                ident = transport.identify()
                self.assertEqual(ident.model, "L3160 Series")
                self.assertEqual(ident.serial, "TEST123456")
                self.assertEqual(transport.exchange(command(b"st", b"\x01")), b"TEST-ST2")
            finally:
                transport.close()
        self.assertEqual(self.util.calls, [("claim", INTERFACE), ("release", INTERFACE), ("dispose", None)])
        self.assertEqual(self.dev.requests[0], EJL)
        self.assertEqual(D4Link.protocol.decode(self.dev.requests[-1])[1], b"\x08")

    def test_read_only_plan_reaches_real_profile_through_d4(self):
        with patch.object(UsbD4Transport, "_devices", return_value=self.pipes()):
            transport = UsbD4Transport(0)
            try:
                engine = ResetEngine(transport, TomlProfiles(), None)
                plan = engine.prepare("L3160")
                self.assertEqual(len(plan.changes), 10)
                self.assertEqual(plan.identity.serial, "TEST123456")
                self.assertFalse(plan.simulated)
                self.assertEqual(self.dev.memory.write_count, 0)
                self.assertEqual(self.dev.memory.read_count, 10)
            finally:
                transport.close()

    def test_timeout_during_handshake_releases_interface(self):
        self.dev.timeout_on_read = True
        with patch.object(UsbD4Transport, "_devices", return_value=self.pipes()):
            with self.assertRaises(ServiceError):
                UsbD4Transport(0)
        self.assertEqual(self.util.calls, [("claim", INTERFACE), ("release", INTERFACE), ("dispose", None)])

    def test_claim_failure_disposes_without_attempting_transmission(self):
        self.util.fail_claim = True
        with self.assertRaises(ServiceError):
            with self.pipes()[0]:
                pass
        self.assertEqual(self.util.calls, [("claim", INTERFACE), ("dispose", None)])
        self.assertEqual(self.dev.requests, [])

    def test_short_write_raises_without_retry(self):
        self.dev.short_write = True
        with self.pipes()[0] as pipe:
            with self.assertRaises(ServiceError):
                pipe.write(EJL)
        self.assertEqual(len(self.dev.requests), 1)
        self.assertEqual(self.util.calls[-2:], [("release", INTERFACE), ("dispose", None)])

    def test_windows_selects_new_backend(self):
        with patch("sys.platform", "win32"), patch("printer_core.usb_win.windows_usb_pipes",
                                                    return_value=self.pipes()) as fn:
            self.assertIn("WinUSB", UsbD4Transport.list_devices()[0][1])
            fn.assert_called_once_with()
