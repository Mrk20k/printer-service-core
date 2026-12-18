# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local recovery marker stored before authorization; never contains the product key."""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path

from .common import hex_id


@dataclass(frozen=True)
class Pending:
    operation_id: str
    transport: str
    serial: str


class PendingStore:
    def __init__(self, directory):
        self.directory = Path(directory)

    def path(self, license_id):
        return self.directory / ("pending-ui-" + hex_id(license_id) + ".json")

    def load(self, license_id):
        path = self.path(license_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        marker = Pending(**data)
        hex_id(marker.operation_id)
        if marker.transport not in ("sim", "usb", "snmp") or not marker.serial:
            raise ValueError("Nieprawidłowy lokalny identyfikator operacji.")
        return marker

    def save(self, license_id, marker):
        path = self.path(license_id)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Exclusive creation prevents a second local process from replacing the
        # only recovery marker before the first operation is reconciled.
        file = path.open("x", encoding="utf-8")
        try:
            with file:
                json.dump(asdict(marker), file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise
        if os.name == "posix":
            fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def clear(self, license_id):
        self.path(license_id).unlink(missing_ok=True)
