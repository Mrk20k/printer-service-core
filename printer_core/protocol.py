# SPDX-License-Identifier: AGPL-3.0-or-later
"""EPSON-CTRL encoding and response parsing, independent of transport."""
import re
import struct
from .models import Profile, ServiceError

def command(name: bytes, payload: bytes = b"") -> bytes:
    if len(name) != 2 or len(payload) > 65535:
        raise ServiceError("Nieprawidłowa ramka EPSON-CTRL.")
    return name + struct.pack("<H", len(payload)) + payload

def _factory(profile: Profile, op: int, payload: bytes) -> bytes:
    check = (op >> 1) | ((op & 1) << 7)
    return command(b"||", struct.pack("<HBBB", profile.read_key, op, op ^ 255, check) + payload)

def read_frame(profile: Profile, address: int) -> bytes:
    return _factory(profile, ord("A"), address.to_bytes(profile.read_width, "little"))

def write_frame(profile: Profile, address: int, value: int) -> bytes:
    return _factory(profile, ord("B"), address.to_bytes(profile.write_width, "little") + bytes([value]) + profile.write_key)

def parse_read(reply: bytes, address: int, width: int) -> int:
    # Parse bytes, not strict ASCII for the entire reply; framing may contain non-ASCII.
    m = re.search(rb"EE:([0-9a-fA-F]+);", reply)
    if not m:
        raise ServiceError("Drukarka nie zwróciła wartości EEPROM.")
    payload = m.group(1)
    # Some firmware always reports a 16-bit address, even for one-byte requests.
    accepted = {width * 2 + 2, 6}
    if len(payload) not in accepted:
        raise ServiceError("Nieprawidłowa długość odpowiedzi EEPROM.")
    number, val = int(payload[:-2],16), int(payload[-2:],16)
    if number != address:
        raise ServiceError("Odpowiedź dotyczy innego adresu EEPROM.")
    return val

def parse_write(reply: bytes) -> None:
    if b":OK;" not in reply:
        raise ServiceError("Brak potwierdzenia zapisu EEPROM.")

def parse_identity(data: bytes, *, fallback_serial: str = ""):
    from .models import PrinterIdentity
    text = data.decode("ascii", errors="ignore")
    if "@EJL ID" in text:
        text = text.split("@EJL ID", 1)[1]
    fields = {}
    for item in text.strip().split(";"):
        key, sep, val = item.partition(":")
        if sep:
            fields[key.strip().lstrip("\x00").upper()] = val.strip()
    return PrinterIdentity(fields.get("MDL", fields.get("MODEL", "")),
                           fields.get("SN", fields.get("SERIALNUMBER", fields.get("SERIAL_NUMBER", fallback_serial))),
                           fields.get("MFG", fields.get("MANUFACTURER", "")),
                           fields.get("FWVER", fields.get("FIRMWARE")))
