# SPDX-License-Identifier: AGPL-3.0-or-later
"""Simulated EEPROM and adapter for the supplied ReInkPy D4 transport."""
from .models import PrinterIdentity, ServiceError
from .protocol import command, parse_identity
from .profiles import TomlProfiles, normalize
from .status import HEADER

# Arbitrary synthetic units for simulator tests, not a hardware overflow threshold.
LAB_COUNTER_ADDRESSES = (48, 49)
LAB_FULL_VALUE = 10000

class Simulator:
    simulated=True
    def __init__(self, model, profiles=None, fault=None, seed=37, *, lab_mode=False):
        self.identity=PrinterIdentity(model,"SIMULATED-0001",firmware="SIM")
        self.profile=(profiles or TomlProfiles()).get(self.identity)
        self.memory={a:seed for a,_ in (*self.profile.reset_values,*self.profile.completion_masks)}
        self.lab_mode = lab_mode
        if lab_mode:
            if normalize(model) != "L3160" or not set(LAB_COUNTER_ADDRESSES).issubset(self.memory):
                raise ServiceError("Symulator laboratoryjny obsługuje L3160.")
            self.memory.update(dict(self.profile.reset_values))
            self.memory.update(dict(zip(LAB_COUNTER_ADDRESSES, (3000).to_bytes(2, "little"))))
        self.fault=fault
        self.read_count=0;self.write_count=0

    def identify(self):
        return self.identity

    def exchange(self, frame):
        if frame[:2]==b"st":
            overflow = self.lab_mode and int.from_bytes(
                bytes(self.memory[a] for a in LAB_COUNTER_ADDRESSES), "little") >= LAB_FULL_VALUE
            payload = bytes((1, 1, 0 if overflow else 4))
            if overflow:
                # A manufactured error for exercising the parser and workflow only.
                payload += bytes((2, 1, 0x10))
            serial = self.identity.serial.encode("ascii")
            payload += bytes((0x40, len(serial))) + serial
            return HEADER + len(payload).to_bytes(2, "little") + payload
        if frame[:2]!=b"||" or len(frame)<9 or int.from_bytes(frame[2:4],"little")!=len(frame)-4:
            raise ServiceError("Błędna ramka symulatora.")
        p=frame[4:]; op=p[2]
        if int.from_bytes(p[:2],"little")!=self.profile.read_key or p[3]!=op^255 or p[4]!=((op>>1)|((op&1)<<7)):
            return b"NA;"
        w=self.profile.read_width if op==65 else self.profile.write_width
        a=int.from_bytes(p[5:5+w],"little")
        if a not in self.memory:
            raise ServiceError("Adres spoza mapy symulatora.")
        if op==65:
            self.read_count+=1
            if self.fault=="read" and self.read_count==1:
                return b"NA;"
            return f"@BDC PS EE:{a:0{w*2}X}{self.memory[a]:02X};".encode()
        if op!=66 or p[6+w:]!=self.profile.write_key:
            return b"NA;"
        self.write_count+=1
        if self.fault=="disconnect" and self.write_count==2:
            raise OSError("Simulated disconnect")
        if self.fault=="ignored" and self.write_count==2:
            return b"||:42:OK;"
        self.memory[a]=p[5+w]
        return b"||:42:OK;"
    def close(self):
        pass

class UsbD4Transport:
    simulated=False

    @staticmethod
    def _devices():
        import logging
        import sys
        logging.getLogger("reinkpy").setLevel(logging.WARNING)
        if sys.platform == "win32":
            from .usb_win import windows_usb_pipes
            return windows_usb_pipes()
        try:
            from reinkpy.usb import UsbIO
            return [d for d in UsbIO.ifind() if d.dev.idVendor==0x04b8]
        except ImportError as exc:
            raise ServiceError("USB wymaga zainstalowania dodatku usb i backendu libusb.") from exc

    @classmethod
    def list_devices(cls):
        return [(i,str(d)) for i,d in enumerate(cls._devices())]

    def __init__(self, index=None):
        devices=self._devices()
        if not devices:
            raise ServiceError("Nie znaleziono interfejsu USB Epson dostępnego przez libusb.")
        if index is None:
            if len(devices)!=1:
                raise ServiceError("Wykryto kilka interfejsów: wybierz właściwy --usb-index.")
            index=0
        if not 0<=index<len(devices):
            raise ServiceError("Nieprawidłowy indeks interfejsu USB.")
        self.io=devices[index]
        # Upstream D4 link expects bytes; PyUSB reads can be array objects.
        from reinkpy.d4 import D4Link
        from reinkpy.epson import EpsonD4
        link=D4Link(self.io)
        driver=EpsonD4(link)
        self.link=link;self.channel=driver.ctrl_channel;self.opened=False
        try:
            self.channel.__enter__()
            self.opened=True
        except Exception as exc:
            # Best-effort release if the upstream handshake fails.
            stack=getattr(link,"_exit_stack",None)
            if stack is not None:
                try:stack.close()
                except Exception:pass
            raise ServiceError(f"Nie udało się otworzyć kanału D4 drukarki ({type(exc).__name__}).") from exc

    def exchange(self,frame):
        try:
            result=self.channel(frame)
            if result is None:
                raise ServiceError("Brak odpowiedzi D4.")
            return bytes(result)
        except Exception as exc:
            raise ServiceError("Błąd komunikacji USB/D4.") from exc

    def identify(self):
        try:
            serial=self.io.info.get("serial_number") or ""
        except Exception:
            serial=""
        self.last_identity_response=None
        self.last_identity_response=self.exchange(command(b"di",b"\x01"))
        return parse_identity(self.last_identity_response,fallback_serial=serial)

    def close(self):
        if self.opened:
            self.opened=False
            try:self.channel.__exit__(None,None,None)
            finally:
                stack=getattr(self.link,"_exit_stack",None)
                if stack is not None:
                    stack.close()
