# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only, bounded device detection on directly attached private IPv4 LANs."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, ip_interface
import os
import socket

from printer_core.models import PrinterIdentity, ServiceError
from printer_core.profiles import normalize
from printer_core.snmp import SnmpTransport
from printer_core.transports import UsbD4Transport

PRIVATE = tuple(IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
MAX_NETWORKS = 3
MAX_TARGETS = 762


@dataclass(frozen=True)
class Device:
    transport: str
    identity: PrinterIdentity
    ip: str = ""
    usb_index: int | None = None

    @property
    def label(self):
        suffix = self.ip if self.transport == "snmp" else self.identity.serial
        return f"Epson {normalize(self.identity.model)}  ·  {suffix}"

    @property
    def supported(self):
        return (self.identity.manufacturer.strip().upper() == "EPSON"
                and normalize(self.identity.model) == "L3160"
                and bool(self.identity.serial))


def local_targets(addresses, active):
    """Only direct RFC1918 links, each capped to the host's own /24."""
    own, networks = set(), []
    for name in sorted(addresses):
        if name not in active:
            continue
        for address in addresses[name]:
            if address.family != socket.AF_INET or not address.netmask:
                continue
            try:
                interface = ip_interface(f"{address.address}/{address.netmask}")
            except ValueError:
                continue
            if interface.version != 4 or not any(interface.ip in n for n in PRIVATE):
                continue
            own.add(interface.ip)
            network = interface.network
            if network.prefixlen < 24:
                network = IPv4Network(f"{interface.ip}/24", strict=False)
            if network not in networks:
                networks.append(network)
    # Avoid scanning unbounded network ranges, regardless of VPN or subnet size.
    targets = {ip for net in networks[:MAX_NETWORKS] for ip in net.hosts()
               if any(ip in n for n in PRIVATE) and ip not in own}
    return tuple(str(ip) for ip in sorted(targets)[:MAX_TARGETS])


def network_targets():
    import psutil
    return local_targets(psutil.net_if_addrs(),
                         {name for name, info in psutil.net_if_stats().items() if info.isup})


def _probe_wifi(ip):
    try:
        transport = SnmpTransport(ip, os.getenv("PRINTER_SNMP_COMMUNITY", "public"), timeout=0.85)
        try:
            identity = transport.identify()
            if identity.manufacturer.strip().upper() == "EPSON" and identity.serial:
                return Device("snmp", identity, ip=ip)
        finally:
            transport.close()
    except (ServiceError, OSError, ValueError):
        return None


def discover_wifi(*, extra_ip="", targets=None, probe=_probe_wifi):
    targets = list((network_targets() if targets is None else targets)[:MAX_TARGETS])
    if extra_ip:
        ip = IPv4Address(extra_ip)
        if not any(ip in n for n in PRIVATE):
            raise ServiceError("Adres ręczny musi należeć do prywatnej sieci lokalnej.")
        targets.insert(0, str(ip))
    with ThreadPoolExecutor(max_workers=48) as pool:
        found = [device for device in pool.map(probe, dict.fromkeys(targets)) if device]
    # A printer can appear on two interfaces. Keep each distinct endpoint.
    return sorted(found, key=lambda d: (not d.supported, d.identity.model, d.ip))


def discover_usb(*, transport_class=UsbD4Transport):
    """Only enumerate and identify existing working D4 interfaces; no driver installation."""
    found = []
    for index, _ in transport_class.list_devices():
        transport = None
        try:
            transport = transport_class(index)
            identity = transport.identify()
            if identity.manufacturer.strip().upper() == "EPSON" and identity.serial:
                found.append(Device("usb", identity, usb_index=index))
        except (ServiceError, OSError, ValueError):
            continue
        finally:
            if transport is not None:
                transport.close()
    return sorted(found, key=lambda d: (not d.supported, d.identity.model, d.identity.serial))
