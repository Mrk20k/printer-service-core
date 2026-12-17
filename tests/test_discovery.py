# SPDX-License-Identifier: AGPL-3.0-or-later
import dataclasses
import socket
from types import SimpleNamespace
import unittest

from printer_core.models import PrinterIdentity
from printer_license.discovery import Device, local_targets, discover_wifi, discover_usb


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

    def test_supported_model_and_detection(self):
        ident = PrinterIdentity("L3160 Series", "TEST")
        device = Device("snmp", ident, "192.168.9.3")
        self.assertTrue(device.supported)
        self.assertFalse(dataclasses.replace(device, identity=PrinterIdentity("L3250", "TEST")).supported)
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
