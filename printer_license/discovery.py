# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only, bounded device detection on directly attached private IPv4 LANs."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, ip_interface
import os
import socket
import sys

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
    usbprint_path: str = ""  # local-only, diagnostic-only locator

    @property
    def label(self):
        suffix = self.ip if self.transport == "snmp" else self.identity.serial
        return f"Epson {normalize(self.identity.model)}  ·  {suffix}"

    @property
    def identified(self):
        """Locally identifiable is not equivalent to a server-approved reset profile."""
        return (self.identity.manufacturer.strip().upper() == "EPSON"
                and bool(normalize(self.identity.model))
                and bool(self.identity.serial.strip()))

    @property
    def connection_label(self):
        return "USBPRINT (test)" if self.usbprint_path else {"usb": "USB", "snmp": "Wi-Fi", "sim": "Symulator"}[self.transport]


@dataclass(frozen=True)
class ScanResult:
    devices: tuple[Device, ...]
    unavailable: tuple[str, ...] = ()


def preferred_device(devices, *, pending=None):
    """Choose only a unique physical identity; never guess between printers.

    An unfinished operation takes precedence over a different new printer and
    must be checked via its original transport. Two endpoints for one printer
    can be resolved deterministically, preferring USB for new operations.
    """
    candidates = [d for d in devices if d.identified]
    if pending is not None:
        candidates = [d for d in candidates if d.transport == pending.transport
                      and d.identity.serial == pending.serial]
    identities = {(d.identity.manufacturer.strip().upper(), normalize(d.identity.model),
                   d.identity.serial) for d in candidates}
    if len(identities) != 1:
        return None
    return min(candidates, key=lambda d: (d.transport != "usb", bool(d.usbprint_path), d.ip, d.usb_index or 0))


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


def _probe_wifi(ip, trace=None):
    try:
        transport = SnmpTransport(ip, os.getenv("PRINTER_SNMP_COMMUNITY", "public"), timeout=0.85)
        try:
            identity = transport.identify()
            if identity.manufacturer.strip().upper() == "EPSON" and identity.serial:
                return Device("snmp", identity, ip=ip)
        finally:
            if trace is not None:
                raw=getattr(transport,"last_identity_response",None)
                # The discovery OID can answer on other vendors' LAN equipment.
                # Only keep evidence identifying itself as Epson.
                if isinstance(raw,bytes) and b"EPSON" in raw.upper():
                    trace.capture("identity",raw)
            transport.close()
    except (ServiceError, OSError, ValueError):
        return None


def discover_wifi(*, extra_ip="", targets=None, probe=_probe_wifi, trace=None):
    targets = list((network_targets() if targets is None else targets)[:MAX_TARGETS])
    if extra_ip:
        ip = IPv4Address(extra_ip)
        if not any(ip in n for n in PRIVATE):
            raise ServiceError("Adres ręczny musi należeć do prywatnej sieci lokalnej.")
        targets.insert(0, str(ip))
    if trace is not None and probe is _probe_wifi:
        probe=lambda ip: _probe_wifi(ip,trace)
    with ThreadPoolExecutor(max_workers=48) as pool:
        found = [device for device in pool.map(probe, dict.fromkeys(targets)) if device]
    # A printer can appear on two interfaces. Keep each distinct endpoint.
    return sorted(found, key=lambda d: (d.identity.model, d.ip))


def discover_usbprint(trace, *, enumerate_interfaces=None, transport_class=None):
    """Called only for PSC-D discovery. Preserve failures, including failed D4 open."""
    from printer_core.usb_print import interfaces, UsbPrintTransport, _event
    found = []
    try:
        candidates = (enumerate_interfaces or interfaces)()
        _event(trace,None,"enumerate","ok")
    except (ServiceError, OSError, ValueError) as exc:
        _event(trace,None,"enumerate","error",exc)
        return found
    for interface in candidates:
        transport = None
        try:
            transport = (transport_class or UsbPrintTransport)(interface, trace)
            identity = transport.identify()
            if identity.manufacturer.upper() == "EPSON" and identity.serial:
                trace.identify(identity)
                found.append(Device("usb", identity, usbprint_path=interface.path))
        except (ServiceError, OSError, ValueError, UnicodeError):
            continue
        finally:
            if transport is not None:
                try:
                    transport.close()
                except (ServiceError,OSError,ValueError):
                    # Closing failed: do not present this session as usable.
                    found = [d for d in found if d.usbprint_path != interface.path]
    return found


def discover_usb(*, transport_class=UsbD4Transport, trace=None):
    """Only enumerate and identify existing working D4 interfaces; no driver installation."""
    found = []
    try:
        listed = transport_class.list_devices()
    except (ServiceError,OSError,ValueError,ImportError):
        # The libusb backend must not hide an independently usable USBPRINT
        # interface. Preserve the previous behavior for ordinary LIVE scans.
        if trace is None or sys.platform != "win32":
            raise
        listed = ()
    for index, _ in listed:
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
                if trace is not None:
                    trace.capture("identity",getattr(transport,"last_identity_response",None))
                try:
                    transport.close()
                except (ServiceError,OSError,ValueError):
                    found = [d for d in found if d.usb_index != index]
    if trace is not None and sys.platform == "win32":
        found.extend(discover_usbprint(trace))
    return sorted(found, key=lambda d: (d.identity.model, d.identity.serial))


def scan_devices(mode, *, extra_ip="", usb=discover_usb, wifi=discover_wifi, trace=None):
    """Bounded read-only discovery. One unavailable transport must not hide the other."""
    if mode == "sim":
        return ScanResult((Device("sim", PrinterIdentity("L3160", "SIMULATED-0001", "EPSON", "SIM")),))
    if mode not in ("auto", "usb", "snmp"):
        raise ServiceError("Nieznany typ połączenia.")
    devices, unavailable = [], []
    if mode in ("auto", "usb"):
        try:
            devices.extend(usb(**({"trace":trace} if trace is not None else {})))
        except (ServiceError, OSError, ValueError, ImportError):
            unavailable.append("USB")
    if mode in ("auto", "snmp"):
        try:
            devices.extend(wifi(extra_ip=extra_ip,**({"trace":trace} if trace is not None else {})))
        except (ServiceError, OSError, ValueError, ImportError):
            unavailable.append("Wi-Fi")
    return ScanResult(tuple(d for d in devices if d.identified), tuple(unavailable))
