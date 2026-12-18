# SPDX-License-Identifier: AGPL-3.0-or-later
import dataclasses
import socket
from types import SimpleNamespace
import unittest

from printer_core.models import PrinterIdentity, ServiceError
from printer_license.discovery import (Device, local_targets, discover_wifi, discover_usb,
                                       preferred_device, scan_devices)


def address(ip, netmask="255.255.255.0"):
    return SimpleNamespace(family=socket.AF_INET, address=ip, netmask=netmask)


class DiscoveryTests(unittest.TestCase):
    def test_only_active_direct_private_links(self):
        targets = local_targets({
            "wifi": [address("192.168.9.9")],
            "public": [address("8.8.8.8")],
            "offline": [address("10.0.0.5")],
            "loopback": [address("127.0.0.1")],
        }, {"wifi", "public", "loopback"})
        self.assertEqual(len(targets), 253)
        self.assertIn("192.168.9.228", targets)
        self.assertNotIn("192.168.9.9", targets)
        self.assertTrue(all(ip.startswith("192.168.9.") for ip in targets))

    def test_large_network_is_capped_to_own_subnet(self):
        targets = local_targets({"wifi": [address("10.9.7.3", "255.0.0.0")]}, {"wifi"})
        self.assertEqual(len(targets), 253)
        self.assertTrue(all(ip.startswith("10.9.7.") for ip in targets))

    def test_detection_does_not_claim_model_is_supported(self):
        ident = PrinterIdentity("L3160 Series", "TEST")
        device = Device("snmp", ident, "192.168.9.3")
        self.assertTrue(device.identified)
        self.assertTrue(dataclasses.replace(device, identity=PrinterIdentity("L3250", "TEST")).identified)
        self.assertFalse(dataclasses.replace(device, identity=PrinterIdentity("L3250", "")).identified)
        result = discover_wifi(targets=["192.168.9.2", "192.168.9.3"],
                               probe=lambda ip: device if ip == device.ip else None)
        self.assertEqual(result, [device])

    def test_usb_enumeration_closes_each_transport(self):
        class USB:
            closed = []
            @classmethod
            def list_devices(cls):
                return [(0, "usb:fake"), (1, "usb:fake2")]
            def __init__(self, index):
                self.index = index
            def identify(self):
                return PrinterIdentity("L3160", f"TEST-{self.index}")
            def close(self):
                self.closed.append(self.index)
        devices = discover_usb(transport_class=USB)
        self.assertEqual([d.usb_index for d in devices], [0, 1])
        self.assertEqual(USB.closed, [0, 1])

    def test_auto_prefers_usb_only_for_same_identity(self):
        wifi = Device("snmp", PrinterIdentity("L3160 Series", "ABC"), ip="192.168.9.4")
        usb = Device("usb", PrinterIdentity("L3160", "ABC"), usb_index=2)
        other = Device("snmp", PrinterIdentity("L3160", "DEF"), ip="192.168.9.5")
        self.assertEqual(preferred_device((wifi,)), wifi)
        self.assertEqual(preferred_device((wifi, usb)), usb)
        self.assertIsNone(preferred_device((wifi, usb, other)))
        self.assertEqual(preferred_device((wifi, usb, other), pending=SimpleNamespace(
            transport="snmp", serial="ABC")), wifi)
        self.assertIsNone(preferred_device((usb, other), pending=SimpleNamespace(
            transport="snmp", serial="ABC")))
        self.assertIsNone(preferred_device(()))

    def test_auto_independent_transports_and_sandbox_no_hardware(self):
        from unittest.mock import Mock
        dev = Device("snmp", PrinterIdentity("L3250", "ABC"), ip="192.168.9.4")
        usb = Mock(side_effect=ServiceError("no driver"))
        wifi = Mock(return_value=[dev])
        result = scan_devices("auto", extra_ip="192.168.9.4", usb=usb, wifi=wifi)
        self.assertEqual(result.devices, (dev,))
        self.assertEqual(result.unavailable, ("USB",))
        usb.assert_called_once_with()
        wifi.assert_called_once_with(extra_ip="192.168.9.4")
        usb.reset_mock(); wifi.reset_mock()
        result = scan_devices("sim", usb=usb, wifi=wifi)
        self.assertEqual(result.devices[0].transport, "sim")
        usb.assert_not_called(); wifi.assert_not_called()
