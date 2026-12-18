# SPDX-License-Identifier: AGPL-3.0-or-later
"""Experimental, diagnostic-only Windows USBPRINT path (no driver changes).

Windows device paths stay local. The standard IEEE1284 ID request is safe for
Epson USBPRINT interfaces; D4 is attempted only for the observed SX235 PID.
"""
import ctypes as C
from dataclasses import dataclass, field, replace
import re
import sys
import time
from uuid import UUID

from .models import ServiceError
from .protocol import command, parse_identity, parse_read
from .profiles import normalize
from .status import decode_st2

GUID = UUID("28d78fad-5a12-11d1-ae5b-0000f803a8c2")
PATH = re.compile(r"^\\\\\?\\USB#VID_04B8&PID_([0-9A-F]{4})(?:&MI_([0-9A-F]{2}))?#[^#]+#\{" +
                  str(GUID) + r"\}$", re.I)
MAX_DEVICES = 8
TIMEOUT_MS = 2500
MAX_FRAME = 4096
MAX_SESSION = 45
MAX_EMPTY_READS = 3
MAX_DUPLICATE_IDENTITIES = 3
D4_ENTER_REPLY = bytes.fromhex("000000080100c500")


@dataclass(frozen=True)
class Interface:
    path: str = field(repr=False)
    pid: str
    mi: str | None

    @classmethod
    def from_path(cls, path):
        m = PATH.fullmatch(path)
        if m:
            return cls(path, m[1].upper(), m[2].upper() if m[2] else None)


class UnsupportedModel(ServiceError):
    pass


class NativeError(ServiceError):
    def __init__(self, stage, code):
        self.code = code
        super().__init__(f"USBPRINT: {stage} (Windows {code}).")


def _bind(dll, name, restype, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = restype, args
    return f


U32 = C.c_uint32
P = C.c_void_p
B = C.c_int
INVALID = P(-1).value


def interfaces():
    """Configuration Manager returns present symbolic links, not registry guesses."""
    if sys.platform != "win32":
        return ()
    cfg = C.WinDLL("cfgmgr32", use_last_error=True, winmode=0x800)
    size = _bind(cfg, "CM_Get_Device_Interface_List_SizeW", U32,
                 C.POINTER(U32), P, C.c_wchar_p, U32)
    listing = _bind(cfg, "CM_Get_Device_Interface_ListW", U32,
                    P, C.c_wchar_p, P, U32, U32)
    guid = (C.c_ubyte * 16).from_buffer_copy(GUID.bytes_le)
    for _ in range(3):  # hotplug between size and list
        n = U32()
        result = size(C.byref(n), guid, None, 0)
        if result or not 1 <= n.value <= 131072:
            raise NativeError("enumerate", int(result))
        buf = C.create_unicode_buffer(n.value)
        result = listing(guid, None, buf, n.value, 0)
        if not result:
            paths = [Interface.from_path(p) for p in buf[:].split(chr(0)) if p]
            return tuple(sorted({p.path.lower(): p for p in paths if p}.values(),
                                key=lambda p: p.path.lower())[:MAX_DEVICES])
    raise NativeError("enumerate", int(result))


class Overlapped(C.Structure):
    _fields_ = [("Internal", C.c_size_t), ("InternalHigh", C.c_size_t),
                ("Offset", U32), ("OffsetHigh", U32), ("hEvent", P)]


# On a defective driver cancellation can remain pending. Keep the event,
# OVERLAPPED and buffer alive until completed, never free in-flight memory.
# Bound outstanding abandoned I/O and fail closed rather than accumulating it.
_abandoned = []


class NativeHandle:
    def __init__(self, path):
        if sys.platform != "win32":
            raise ServiceError("USBPRINT jest dostępny wyłącznie w Windows.")
        if Interface.from_path(path) is None:
            raise ServiceError("Nieprawidłowy interfejs USBPRINT Epson.")
        k = C.WinDLL("kernel32", use_last_error=True, winmode=0x800)
        self.close_handle = _bind(k, "CloseHandle", B, P)
        self.wait = _bind(k, "WaitForSingleObject", U32, P, U32)
        self.event = _bind(k, "CreateEventW", P, P, B, B, C.c_wchar_p)
        self.cancel = _bind(k, "CancelIoEx", B, P, C.POINTER(Overlapped))
        self.result = _bind(k, "GetOverlappedResult", B, P, C.POINTER(Overlapped),
                            C.POINTER(U32), B)
        self.read_fn = _bind(k, "ReadFile", B, P, P, U32, C.POINTER(U32), C.POINTER(Overlapped))
        self.write_fn = _bind(k, "WriteFile", B, P, P, U32, C.POINTER(U32), C.POINTER(Overlapped))
        self.ioctl_fn = _bind(k, "DeviceIoControl", B, P, U32, P, U32, P, U32,
                             C.POINTER(U32), C.POINTER(Overlapped))
        create = _bind(k, "CreateFileW", P, C.c_wchar_p, U32, U32, P, U32, U32, P)
        for item in _abandoned[:]:
            if self.wait(item[0], 0) == 0:
                self.close_handle(item[0])
                _abandoned.remove(item)
        if len(_abandoned) >= 8:
            raise ServiceError("USBPRINT: nie zakończono wcześniejszych żądań. Uruchom program ponownie.")
        # Same read/write access and sharing as successful hardware probe.
        self.handle = create(path, 0xC0000000, 3, None, 3, 0x40000000, None)
        if self.handle in (None, INVALID):
            raise NativeError("open", C.get_last_error())

    def close(self):
        if self.handle not in (None, INVALID):
            h, self.handle = self.handle, None
            self.close_handle(h)

    def transfer(self, operation, data=0, timeout=TIMEOUT_MS):
        if self.handle is None:
            raise ServiceError("USBPRINT: kanał zamknięty.")
        buf = C.create_string_buffer(data)
        size = len(data) if isinstance(data, bytes) else data
        ev = self.event(None, True, False, None)
        if not ev:
            raise NativeError(operation, C.get_last_error())
        ov = Overlapped(hEvent=ev)
        count = U32()
        retained = False
        try:
            if operation == "ieee1284":
                ok = self.ioctl_fn(self.handle, 0x220034, None, 0, buf, size,
                                   C.byref(count), C.byref(ov))
            else:
                fn = self.read_fn if operation == "read" else self.write_fn
                ok = fn(self.handle, buf, size, C.byref(count), C.byref(ov))
            if not ok:
                error = C.get_last_error()
                if error != 997:  # ERROR_IO_PENDING
                    raise NativeError(operation, error)
                if self.wait(ev, timeout) != 0:
                    self.cancel(self.handle, C.byref(ov))
                    if self.wait(ev, 1000) != 0:
                        _abandoned.append((ev, ov, buf, count))
                        retained = True
                    raise NativeError(operation, 1460)  # ERROR_TIMEOUT
            if not self.result(self.handle, C.byref(ov), C.byref(count), False):
                raise NativeError(operation, C.get_last_error())
            if count.value > size:
                raise ServiceError("USBPRINT: nieprawidłowa długość odpowiedzi.")
            return count.value if operation == "write" else bytes(buf.raw[:count.value])
        finally:
            if not retained:
                self.close_handle(ev)


def _model(pid, name):
    # Observed IEEE1284 ID from the user's SX235W. Do not globally alias SX235
    # or approve a reset based on USB descriptors. Diagnostic-only mapping.
    n = normalize(name)
    if pid == "0885" and n in ("STYLUS SX235", "SX235", "SX235W", "STYLUS SX235W"):
        return "SX235W"
    return n


def _event(trace, interface, stage, result, exc=None):
    if trace is not None:
        trace.usbprint(stage, result, pid=interface.pid if interface else None,
                       mi=interface.mi if interface else None,
                       winerror=exc.code if isinstance(exc, NativeError) else None)


class UsbPrintPipe:
    """One bounded, framed byte pipe over the active Windows printer driver."""
    def __init__(self, interface, trace=None, *, open_native=NativeHandle):
        self.interface, self.trace, self.open_native = interface, trace, open_native
        self.handle = None
        self.buffer = bytearray()
        self.stage = "open"
        self.failed = False
        self.deadline = 0

    def event(self, stage, result, exc=None):
        _event(self.trace, self.interface, stage, result, exc)

    def __enter__(self):
        self.deadline = time.monotonic() + MAX_SESSION
        try:
            self.handle = self.open_native(self.interface.path)
            self.event("open", "ok")
            self.stage = "ieee1284"
            # Standard class request, never vendor SET or soft reset.
            raw = self.handle.transfer("ieee1284", 4094)
            if len(raw) < 3:
                raise ServiceError("USBPRINT: brak identyfikatora IEEE1284.")
            data = raw[2:].rstrip(b"\0\r\n")
            self.identity = parse_identity(data)
            if self.identity.manufacturer.upper() != "EPSON":
                raise ServiceError("USBPRINT: urządzenie nie potwierdziło producenta Epson.")
            if self.trace is not None:
                self.trace.capture("identity", data)
            self.event("ieee1284", "ok")
            fields = dict(p.split(":", 1) for p in data.decode("ascii").split(";") if ":" in p)
            self.stage = "d4_enter"
            if self.interface.pid != "0885" or _model(self.interface.pid, self.identity.model) != "SX235W" or "D4" not in fields.get("CMD","").split(","):
                raise UnsupportedModel("USBPRINT: model wykryty, lecz eksperymentalny D4 ograniczono do SX235W.")
            return self
        except Exception as exc:
            self.event(self.stage, "unsupported" if isinstance(exc,UnsupportedModel) else "error", exc)
            self.close()
            raise

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            handle.close()

    def _transfer(self, op, data):
        if self.failed or self.handle is None:
            raise ServiceError("USBPRINT: transmisja zakończona.")
        try:
            remaining = int((self.deadline-time.monotonic())*1000)
            if remaining <= 0:
                raise NativeError(op, 1460)
            return self.handle.transfer(op, data, min(TIMEOUT_MS, remaining))
        except Exception as exc:
            self.failed = True
            self.event(self.stage, "error", exc)
            raise

    def _frame(self, direction, frame):
        if self.trace is not None and self.stage != "d4_enter":
            self.trace.usbprint_frame(self.stage, direction, frame)

    def write(self, data):
        count = self._transfer("write", data)
        if count != len(data):
            self.failed = True
            self.event(self.stage, "error")
            raise ServiceError("USBPRINT: niepełna transmisja; nie ponawiam polecenia.")
        self._frame("tx", data)
        return count

    def read(self):
        # Supply exactly one complete D4 frame to existing ReInkPy; USB
        # packets can split a header or coalesce several D4 frames.
        try:
            empty_reads = 0
            while True:
                if len(self.buffer) >= 6:
                    length = int.from_bytes(self.buffer[2:4], "big")
                    if not 6 <= length <= MAX_FRAME:
                        raise ServiceError("USBPRINT: nieprawidłowa długość D4.")
                    if len(self.buffer) >= length:
                        frame = bytes(self.buffer[:length])
                        del self.buffer[:length]
                        if self.stage == "d4_enter":
                            if frame != D4_ENTER_REPLY:
                                raise ServiceError("USBPRINT: brak potwierdzenia wejścia D4.")
                            self.event("d4_enter", "ok")
                            self.stage = "d4_init"
                        else:
                            self._frame("rx", frame)
                        return frame
                data = self._transfer("read", 512)
                if not data:
                    # An empty successful native read is not a D4 frame.
                    # Allow bounded zero-length reads, never retry a write
                    # or a Windows I/O error.
                    empty_reads += 1
                    if empty_reads > MAX_EMPTY_READS:
                        raise ServiceError("USBPRINT: pusta odpowiedź D4.")
                    continue
                empty_reads = 0
                self.buffer.extend(data)
                if len(self.buffer) > MAX_FRAME + 512:
                    raise ServiceError("USBPRINT: przekroczono limit odpowiedzi.")
        except Exception as exc:
            if not self.failed:
                self.event(self.stage, "error", exc)
            self.failed = True
            raise


class UsbPrintTransport:
    """Use existing Epson D4 logic, with an explicit read-only command boundary."""
    simulated = False
    read_only = True

    def __init__(self, interface, trace=None, *, pipe_factory=UsbPrintPipe):
        from reinkpy.d4 import D4Link, protocol_0x20
        from reinkpy.epson import EpsonD4
        self.pipe = pipe_factory(interface, trace)
        self.trace, self.interface = trace, interface
        self.link = D4Link(self.pipe)
        self.channel = EpsonD4(self.link).ctrl_channel
        self.opened = self.link_open = False
        self.last_identity_response = None
        try:
            self.link.__enter__()
            self.link_open = True
            self.pipe.event("d4_init", "ok")
            self.pipe.stage = "channel_open"
            # IEEE 1284.4 rev 0x20: maximum outstanding credit=0 asks
            # the peer not to grant credit. Request one packet at a time
            # for this experimental channel, not the upstream zero default.
            self.rev20 = self.link.txn.protocol is protocol_0x20
            if self.rev20:
                reply = self.link.txn("OpenChannel", *self.channel.cid, 0x100, 0x100, 1)
            else:
                reply = self.link.txn("OpenChannel", *self.channel.cid)
            if reply is None or reply.result != 0 or (reply.sidP, reply.sidS) != self.channel.cid:
                raise ServiceError("USBPRINT: kanał EPSON-CTRL odrzucony.")
            self.opened = True
            # ReInkPy accounts for header and CreditRequestReply grants,
            # but not the initial grant in OpenChannelReply.
            granted = getattr(reply, "grantedCredit", None)
            if self.rev20 and granted is not None:
                self.channel.credit += granted
            self.pipe.event("channel_open", "ok")
        except Exception as exc:
            if not isinstance(exc, UnsupportedModel):
                self.pipe.event(self.pipe.stage, "error", exc)
            # If initialization succeeded, try a normal Exit; never retry
            # failed wire I/O or send reset/recovery commands.
            try:
                self._cleanup()
            except Exception as cleanup_error:
                self.pipe.event(self.pipe.stage, "error", cleanup_error)
            raise ServiceError("USBPRINT: nie udało się otworzyć EPSON-CTRL.") from exc

    def _allowed(self, frame):
        return (frame in (command(b"di", b"\x01"), command(b"st", b"\x01"))
                or isinstance(frame, bytes) and len(frame) in (10, 11)
                and frame[:2] == b"||" and int.from_bytes(frame[2:4], "little") == len(frame)-4
                and frame[6:9] == bytes((65, 190, 160)))

    def _ensure_credit(self):
        if self.channel.credit > 0 or not self.rev20:
            return
        # Avoid ReInkPy's implicit requests with maxCredit=0. Only send
        # application data after a successful grant on the expected channel.
        if self.link.txn.credit <= 0:
            raise ServiceError("USBPRINT: brak kredytu kanału transakcyjnego D4.")
        reply = self.link.txn("CreditRequest", *self.channel.cid, 1)
        if (reply is None or reply.result != 0
                or (reply.sidP, reply.sidS) != self.channel.cid
                or self.channel.credit <= 0):
            raise ServiceError("USBPRINT: nie przyznano kredytu EPSON-CTRL.")

    def exchange(self, frame):
        if not self.opened or not self._allowed(frame):
            raise ServiceError("USBPRINT: dozwolone są wyłącznie polecenia odczytu.")
        stage = {"di":"identify", "st":"status", "||":"eeprom"}[frame[:2].decode("ascii")]
        self.pipe.stage = stage
        try:
            # Channel.__call__ does not verify that send succeeded. Do not
            # accept a previous reply when the protocol granted no TX credit.
            self._ensure_credit()
            if self.channel.send(frame) is None:
                raise ServiceError("USBPRINT: brak kredytu transmisji D4.")
            raw = self.channel.retreive()
            for attempt in range(MAX_DUPLICATE_IDENTITIES + 1):
                if not isinstance(raw, bytes) or not raw:
                    raise ServiceError("USBPRINT: brak odpowiedzi EPSON-CTRL.")
                if stage == "status":
                    try:
                        decode_st2(raw)
                    except ServiceError:
                        if self.trace is not None:
                            self.trace.capture("status", raw)
                        # SX235 hardware has returned the exact previous di
                        # response in place of ST2. Only skip that known
                        # duplicate; do not treat arbitrary data as status.
                        if (raw != self.last_identity_response
                                or attempt == MAX_DUPLICATE_IDENTITIES):
                            raise
                        self.pipe.event(stage, "error")
                        # Wait for the outstanding reply without sending st
                        # again or flushing the stream. Native I/O deadlines
                        # and the finite duplicate limit bound this wait.
                        raw = self.channel.retreive()
                        continue
                elif stage == "identify":
                    ident = parse_identity(raw)
                    if (ident.manufacturer.upper() != "EPSON"
                            or not ident.model
                            or _model(self.interface.pid, ident.model) !=
                               _model(self.interface.pid, self.pipe.identity.model)):
                        if self.trace is not None:
                            self.trace.capture("identity", raw)
                        raise ServiceError("USBPRINT: nieprawidłowa tożsamość D4.")
                else:
                    address = int.from_bytes(frame[9:], "little")
                    try:
                        parse_read(raw, address, len(frame)-9)
                    except ServiceError:
                        if self.trace is not None:
                            self.trace.capture("eeprom", raw, address)
                        raise
                self.pipe.event(stage, "ok")
                return raw
        except Exception as exc:
            self.pipe.event(stage, "error", exc)
            raise ServiceError("USBPRINT: nie udało się odczytać danych.") from exc

    def identify(self):
        self.last_identity_response = self.exchange(command(b"di", b"\x01"))
        if self.trace is not None:
            self.trace.capture("identity", self.last_identity_response)
        ident = parse_identity(self.last_identity_response)
        model = _model(self.interface.pid, ident.model)
        if ident.manufacturer.upper() != "EPSON" or model != _model(self.interface.pid, self.pipe.identity.model):
            raise ServiceError("USBPRINT: tożsamość D4 nie zgadza się z IEEE1284.")
        # Older printers may omit SN in di. Recover it only from this
        # same printer's ST2 (not Windows device path/port/guessed serial).
        if not ident.serial:
            raw = self.exchange(command(b"st", b"\x01"))
            if self.trace is not None:
                self.trace.capture("status", raw)
            serial = decode_st2(raw)["serial_ascii"]
            if not serial:
                self.pipe.event("identify", "error")
                raise ServiceError("USBPRINT: brak potwierdzonego numeru seryjnego.")
            ident = replace(ident, serial=serial)
        return replace(ident, model=model)

    def _cleanup(self):
        try:
            if self.link_open and not self.pipe.failed:
                if self.opened:
                    self.pipe.stage = "channel_close"
                    reply = self.link.txn("CloseChannel", *self.channel.cid)
                    if reply is None or reply.result != 0:
                        raise ServiceError("USBPRINT: nie potwierdzono zamknięcia kanału.")
                    self.pipe.event("channel_close", "ok")
                self.pipe.stage = "d4_exit"
                reply = self.link.txn("Exit")
                if reply is None or reply.result != 0:
                    raise ServiceError("USBPRINT: nie potwierdzono wyjścia D4.")
                self.pipe.event("d4_exit", "ok")
        finally:
            self.opened = self.link_open = False
            stack = getattr(self.link,"_exit_stack",None)
            try:
                if stack is not None:
                    stack.close()
            finally:
                self.pipe.close()

    def close(self):
        try:
            self._cleanup()
        except Exception as exc:
            self.pipe.event(self.pipe.stage, "error", exc)
            raise
