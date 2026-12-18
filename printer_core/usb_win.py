# SPDX-License-Identifier: AGPL-3.0-or-later
"""Epson Utility (WinUSB) byte pipe for the verified L3160 USB descriptor.

This module does not install drivers, detach the printer driver, switch the
configuration, or claim any scanner/printing interface. D4 framing lives in
the existing ReInkPy adapter.
"""
from .models import ServiceError

VID = 0x04B8
PID = 0x1157
INTERFACE = 2
OUT = 0x08
IN = 0x89
TIMEOUT_MS = 2000


class WindowsUsbPipe:
    """The exact bulk interface proven to answer D4 on the physical L3160."""
    def __init__(self, dev, util, packet_size):
        self.dev = dev
        self.util = util
        self.packet_size = packet_size
        self.claimed = False

    def __str__(self):
        return f"WinUSB Epson {VID:04X}:{PID:04X} bus={self.dev.bus} address={self.dev.address} MI_02"

    @property
    def info(self):
        # The D4 identity is authoritative. Avoid an additional USB string
        # descriptor request through an unrelated composite interface.
        return {}

    def __enter__(self):
        if self.claimed:
            raise ServiceError("Interfejs USB został już otwarty.")
        try:
            self.util.claim_interface(self.dev, INTERFACE)
        except Exception as exc:
            try:
                self.util.dispose_resources(self.dev)
            except Exception:
                pass
            raise ServiceError("Nie można otworzyć EPSON Utility (WinUSB). Zamknij inne narzędzia Epson.") from exc
        self.claimed = True
        return self

    def __exit__(self, *exc):
        if self.claimed:
            self.claimed = False
            try:
                self.util.release_interface(self.dev, INTERFACE)
            finally:
                self.util.dispose_resources(self.dev)
        return False

    def write(self, data):
        if not self.claimed:
            raise ServiceError("Kanał WinUSB nie jest otwarty.")
        # Timeouts are bounded and physical writes are never automatically retried.
        count = self.dev.write(OUT, data, timeout=TIMEOUT_MS)
        if count != len(data):
            raise ServiceError("Niepełna transmisja do drukarki USB.")
        return count

    def read(self):
        if not self.claimed:
            raise ServiceError("Kanał WinUSB nie jest otwarty.")
        return bytes(self.dev.read(IN, self.packet_size, timeout=TIMEOUT_MS))


def _verified_packet_size(dev):
    """Match only the observed vendor-specific Utility interface (not USBPRINT)."""
    matches = []
    for cfg in dev:
        for i in cfg:
            if (i.bInterfaceNumber != INTERFACE or i.bAlternateSetting != 0
                    or i.bInterfaceClass != 0xFF or i.bInterfaceProtocol != 1):
                continue
            endpoints = {e.bEndpointAddress: e for e in i}
            if set(endpoints) != {OUT, IN}:
                continue
            if any((e.bmAttributes & 3) != 2 or e.wMaxPacketSize not in (64, 512)
                   for e in endpoints.values()):
                continue
            matches.append(endpoints[IN].wMaxPacketSize)
    # Do not select ambiguous alternate configurations or guess endpoint addresses.
    return matches[0] if len(matches) == 1 else None


def windows_usb_pipes(*, find=None, util=None):
    """Lazy backend load, with injection hooks for hardware-independent tests."""
    if find is None:
        try:
            import libusb_package
            import usb.core
            import usb.util
            util = usb.util
        except ImportError as exc:
            raise ServiceError('Brak bibliotek WinUSB. Zainstaluj: py -3 -m pip install -e ".[usb]"') from exc
        backend = libusb_package.get_libusb1_backend()
        if backend is None:
            raise ServiceError("Nie udało się załadować biblioteki libusb dostarczonej z aplikacją.")
        def find():
            return usb.core.find(find_all=True, idVendor=VID, idProduct=PID, backend=backend)

    found = []
    try:
        for dev in find():
            if dev.idVendor != VID or dev.idProduct != PID:
                continue
            size = _verified_packet_size(dev)
            if size is not None:
                found.append(WindowsUsbPipe(dev, util, size))
    except Exception as exc:
        raise ServiceError("Nie udało się odczytać deskryptorów urządzenia USB Epson.") from exc
    return sorted(found, key=lambda x: (x.dev.bus or 0, x.dev.address or 0))
