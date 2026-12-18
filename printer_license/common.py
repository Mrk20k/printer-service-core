# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared wire format and deliberately non-hardware sandbox profile."""
import hashlib
import json
import re
from dataclasses import asdict

from printer_core.models import PrinterIdentity, Profile, ServiceError
from printer_core.profiles import normalize

API_VERSION = 2
MAX_STEPS = 64
MAX_BODY = 32768
MODES = ("sandbox", "live", "diagnostic")


class ApiError(ServiceError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def exact_fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ApiError(400, "Nieprawidłowe pola żądania.")


def hex_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ApiError(400, "Nieprawidłowy identyfikator operacji.")
    return value


def safe_text(value, limit=128):
    return (isinstance(value, str) and 1 <= len(value) <= limit
            and value.strip() == value and all(32 <= ord(ch) < 127 for ch in value))


def identity_from_dict(value):
    exact_fields(value, ("model", "serial", "manufacturer", "firmware"))
    if (not all(safe_text(value[x]) for x in ("model", "serial", "manufacturer"))
            or (value["firmware"] is not None and not safe_text(value["firmware"]))):
        raise ApiError(400, "Nieprawidłowa tożsamość drukarki.")
    if value["manufacturer"].upper() != "EPSON":
        raise ApiError(400, "Obsługiwane są drukarki Epson.")
    return PrinterIdentity(**value)


def identity_dict(identity):
    return asdict(identity)


def mode_value(value):
    if value not in MODES:
        raise ApiError(400, "Nieprawidłowy tryb licencji.")
    return value


class SandboxProfiles:
    """Fake credentials; no hardware write keys in the testing path."""
    def get(self, identity):
        if normalize(identity.model) != "L3160" or identity.serial != "SIMULATED-0001":
            raise ServiceError("Sandbox obsługuje wyłącznie symulator L3160.")
        # Deliberately fake keys, separate from the actual source database.
        return Profile("L3160", ("L3160",), 0xD3A5, b"DEMOONLY", 2, 2,
                       ((28, 0), (52, 0), (53, 0), (54, 94), (55, 94),
                        (47, 0), (48, 0), (49, 0), (50, 0), (51, 0)),
                       source="SYNTHETIC_SANDBOX")


def verify_frame(frame_hex, addr, width, opcode, *, value=None, read_key=None):
    """Check that the server frame matches the declared operation and address."""
    if not isinstance(frame_hex, str) or not 1 <= len(frame_hex) <= 128 or not re.fullmatch(r"[a-fA-F0-9]+", frame_hex):
        raise ServiceError("Nieprawidłowa ramka serwera.")
    try:
        frame = bytes.fromhex(frame_hex)
    except ValueError as exc:
        raise ServiceError("Nieprawidłowy HEX ramki.") from exc
    extra = 0 if opcode == 65 else 9
    size = 9 + width + extra
    if (width not in (1, 2) or type(addr) is not int or not 0 <= addr < 2 ** (8 * width)
            or len(frame) != size or frame[:2] != b"||"
            or int.from_bytes(frame[2:4], "little") != size - 4
            or frame[6:9] != bytes((opcode, opcode ^ 255, (opcode >> 1) | ((opcode & 1) << 7)))
            or int.from_bytes(frame[9:9 + width], "little") != addr
            or (read_key is not None and frame[4:6] != read_key)
            or (opcode == 66 and frame[9 + width] != value)):
        raise ServiceError("Ramka nie odpowiada zadeklarowanemu poleceniu.")
    return frame
