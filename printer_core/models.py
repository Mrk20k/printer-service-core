# SPDX-License-Identifier: AGPL-3.0-or-later
from dataclasses import dataclass, field
from typing import Protocol
import hashlib
import json

class ServiceError(RuntimeError):
    """Expected service failure; safe to display in the UI."""

@dataclass(frozen=True)
class PrinterIdentity:
    model: str
    serial: str
    manufacturer: str = "EPSON"
    firmware: str | None = None

    def __post_init__(self):
        if not self.model.strip():
            raise ServiceError("Brak rozpoznanego modelu drukarki.")

@dataclass(frozen=True)
class Profile:
    model: str
    aliases: tuple[str, ...]
    read_key: int = field(repr=False)
    write_key: bytes = field(repr=False)
    read_width: int
    write_width: int
    reset_values: tuple[tuple[int, int], ...]
    source: str = "ReInkPy"
    completion_masks: tuple[tuple[int, int], ...] = ()
    completion_review: bool = False

    def __post_init__(self):
        if not (0 <= self.read_key <= 65535) or len(self.write_key) != 8:
            raise ServiceError("Brak poprawnego profilu kluczy serwisowych.")
        if self.read_width not in (1, 2) or self.write_width not in (1, 2):
            raise ServiceError("Nieobsługiwana szerokość adresu EEPROM.")
        if not self.reset_values:
            raise ServiceError("Brak wartości resetu.")
        seen = set()
        for addr, value in (*self.reset_values, *self.completion_masks):
            if addr in seen or not (0 <= addr < 2**(8*min(self.read_width, self.write_width))) or not (0 <= value <= 255):
                raise ServiceError("Niejednoznaczny lub nieprawidłowy profil EEPROM.")
            seen.add(addr)

    @property
    def fingerprint(self) -> str:
        # Internal integrity check; never log the raw keys.
        b = json.dumps([self.model, self.aliases, self.read_key, self.write_key.hex(),
                        self.read_width, self.write_width, self.reset_values,
                        self.completion_masks, self.completion_review, self.source],
                       separators=(",", ":"), ensure_ascii=True).encode()
        return hashlib.sha256(b).hexdigest()

class ProfileRepository(Protocol):
    def get(self, identity: PrinterIdentity) -> Profile: ...

class Transport(Protocol):
    simulated: bool
    def identify(self) -> PrinterIdentity: ...
    def exchange(self, frame: bytes) -> bytes: ...
    def close(self) -> None: ...

class Journal(Protocol):
    def create(self, operation_id: str, record: dict) -> None: ...
    def append(self, operation_id: str, event: dict) -> None: ...
