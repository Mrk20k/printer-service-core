# SPDX-License-Identifier: AGPL-3.0-or-later
"""Conservative decoder for Epson binary @BDC ST2 (unknown fields retained)."""
from .models import ServiceError

HEADER = b"@BDC ST2\r\n"
STATES = {0: "error", 1: "self_test", 2: "busy", 3: "waiting",
          4: "idle", 7: "cleaning", 8: "initializing"}
FIELDS = {0x01: "status", 0x02: "error", 0x06: "paper_path",
          0x0F: "ink_information", 0x10: "loading_path",
          0x13: "cancel", 0x19: "job_information",
          0x36: "paper_counts", 0x37: "maintenance_box",
          0x40: "serial_number"}

def decode_st2(raw: bytes) -> dict:
    if raw.startswith(b"\x00"):
        raw = raw[1:]
    if not raw.startswith(HEADER) or len(raw) < len(HEADER) + 2:
        raise ServiceError("Brak rozpoznanego nagłówka ST2.")
    n = len(HEADER)
    payload = raw[n + 2:]
    if int.from_bytes(raw[n:n + 2], "little") != len(payload):
        raise ServiceError("Nieprawidłowa długość danych ST2.")
    fields = []
    pos = 0
    known = {}
    while pos < len(payload):
        if pos + 2 > len(payload):
            raise ServiceError("Niepełny nagłówek pola ST2.")
        tag, size = payload[pos:pos + 2]
        pos += 2
        if pos + size > len(payload):
            raise ServiceError("Niepełne pole ST2.")
        value = payload[pos:pos + size]
        fields.append({"tag": f"{tag:02X}", "name": FIELDS.get(tag, "unknown"),
                       "value_hex": value.hex()})
        if tag in (1, 2, 0x40):
            if tag in known:
                raise ServiceError("Niejednoznaczne pole ST2.")
            known[tag] = value
        pos += size
    status = known.get(1, b"")
    error = known.get(2)
    if len(status) != 1 or (error is not None and len(error) != 1):
        raise ServiceError("Nieprawidłowy kod stanu/błędu ST2.")
    serial = known.get(0x40, b"")
    # Keep raw identity/confirmation format unchanged elsewhere.
    serial_ascii = serial.decode("ascii") if serial and all(32 <= x < 127 for x in serial) else None
    return {"state": STATES.get(status[0], "unknown"),
            "status_code": f"{status[0]:02X}",
            "error_code": None if error is None else f"{error[0]:02X}",
            "serial_ascii": serial_ascii,
            "fields": fields}
