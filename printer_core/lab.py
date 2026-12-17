# SPDX-License-Identifier: AGPL-3.0-or-later
"""Developer laboratory: immutable snapshots and a simulator-only overflow scenario."""
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4
import hashlib
import hmac
import json
import os
import re

from .engine import ResetEngine, ResetPlan, now
from .models import PrinterIdentity, ServiceError
from .profiles import normalize
from .status import decode_st2
from .transports import Simulator, LAB_COUNTER_ADDRESSES, LAB_FULL_VALUE

SCHEMA = 1

def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")

def _digest(data):
    return hashlib.sha256(_canonical(data)).hexdigest()

@dataclass(frozen=True)
class Snapshot:
    backup_id: str
    created_at: str
    identity: PrinterIdentity
    profile_fingerprint: str
    simulated: bool
    cells: tuple[tuple[int, int], ...]

    def payload(self):
        return {"schema": SCHEMA, "backup_id": self.backup_id, "created_at": self.created_at,
                "identity": asdict(self.identity), "profile_fingerprint": self.profile_fingerprint,
                "simulated": self.simulated,
                "cells": [{"address": a, "value": v} for a, v in self.cells]}

    def document(self):
        data = self.payload()
        return {**data, "sha256": _digest(data)}

    @classmethod
    def from_document(cls, document):
        try:
            if not isinstance(document, dict):
                raise ValueError()
            data = dict(document)
            checksum = data.pop("sha256")
            if not isinstance(checksum, str) or not hmac.compare_digest(checksum, _digest(data)):
                raise ValueError()
            if set(data) != {"schema", "backup_id", "created_at", "identity",
                             "profile_fingerprint", "simulated", "cells"}:
                raise ValueError()
            if (type(data["schema"]) is not int or data["schema"] != SCHEMA
                or type(data["simulated"]) is not bool
                or not re.fullmatch(r"[a-f0-9]{32}", data["backup_id"])
                or not re.fullmatch(r"[a-f0-9]{64}", data["profile_fingerprint"])
                or not isinstance(data["created_at"], str)):
                raise ValueError()
            ident = data["identity"]
            if not isinstance(ident, dict) or set(ident) != {"model", "serial", "manufacturer", "firmware"}:
                raise ValueError()
            if (not all(isinstance(ident[k], str) and ident[k].strip()
                        for k in ("model", "serial", "manufacturer"))
                or (ident["firmware"] is not None and not isinstance(ident["firmware"], str))):
                raise ValueError()
            if not isinstance(data["cells"], list) or not 1 <= len(data["cells"]) <= 65536:
                raise ValueError()
            cells = []
            seen = set()
            for item in data["cells"]:
                if not isinstance(item, dict) or set(item) != {"address", "value"}:
                    raise ValueError()
                a, v = item["address"], item["value"]
                if (type(a) is not int or type(v) is not int
                    or not 0 <= a <= 65535 or not 0 <= v <= 255 or a in seen):
                    raise ValueError()
                seen.add(a)
                cells.append((a, v))
            return cls(data["backup_id"], data["created_at"], PrinterIdentity(**ident),
                       data["profile_fingerprint"], data["simulated"], tuple(cells))
        except (TypeError, ValueError, KeyError) as exc:
            raise ServiceError("Nieprawidłowa kopia EEPROM lub suma kontrolna.") from exc

def save_snapshot(path, snapshot):
    """Exclusive file creation; incomplete data after a crash cannot pass checksum."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(snapshot.document(), f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    # Flush the directory entry where supported; Windows has no portable equivalent.
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

def load_snapshot(path):
    try:
        with Path(path).open("rb") as f:
            raw = f.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("File too large")
        return Snapshot.from_document(json.loads(raw))
    except (ValueError, UnicodeError) as exc:
        raise ServiceError("Nie można odczytać kopii EEPROM.") from exc

class LabEngine(ResetEngine):
    """Shares the normal engine's verified, journaled writes; no arbitrary address API."""

    def backup(self, expected_model, path):
        plan = self.prepare(expected_model)
        if not plan.identity.serial.strip():
            raise ServiceError("Kopia wymaga numeru seryjnego drukarki.")
        prof = self.profiles.get(plan.identity)
        # Read twice and ensure the identity did not change.
        if self._identity(expected_model) != plan.identity or any(
                self._read(prof, a) != old for a, old, _ in plan.changes):
            raise ServiceError("Stan drukarki zmienił się podczas odczytu kopii.")
        snapshot = Snapshot(uuid4().hex, now(), plan.identity, plan.profile_fingerprint,
                            plan.simulated, tuple((a, old) for a, old, _ in plan.changes))
        save_snapshot(path, snapshot)
        if load_snapshot(path) != snapshot:
            raise ServiceError("Nie udało się potwierdzić zapisanej kopii.")
        return snapshot

    def _snapshot_plan(self, expected_model, snapshot):
        # Even callers using the Python API must provide a structurally valid snapshot.
        snapshot = Snapshot.from_document(snapshot.document())
        plan = self.prepare(expected_model)
        if (snapshot.identity != plan.identity or snapshot.profile_fingerprint != plan.profile_fingerprint
                or snapshot.simulated != plan.simulated):
            raise ServiceError("Kopia dotyczy innej drukarki, profilu lub rodzaju transportu.")
        if tuple(a for a, _ in snapshot.cells) != tuple(a for a, _, _ in plan.changes):
            raise ServiceError("Kopia nie odpowiada pełnej mapie resetu.")
        prof = self.profiles.get(plan.identity)
        targets = dict(snapshot.cells)
        if not plan.simulated:
            if normalize(plan.identity.model) != "L3160" or prof.completion_review or prof.completion_masks:
                raise ServiceError("Przywracanie na fizycznym sprzęcie dostępne tylko dla profilu L3160 bez etapu końcowego.")
            # Recover only a partially or fully reset map, not a printer that has
            # accumulated new ink after its baseline was captured.
            if any(old not in (targets[a], reset) for a, old, reset in plan.changes):
                raise ServiceError("Stan odbiega od kopii i wartości resetu; przywracanie zablokowane.")
        return replace(plan, changes=tuple((a, old, targets[a]) for a, old, _ in plan.changes))

    def preview_restore(self, expected_model, snapshot):
        return self._snapshot_plan(expected_model, snapshot)

    def restore(self, plan, snapshot, *, confirmed_serial, absorber_serviced=False,
                no_printing_since_backup=False):
        if not plan.simulated and not (absorber_serviced and no_printing_since_backup):
            raise ServiceError("Odzyskiwanie na sprzęcie wymaga obsługi absorbera i potwierdzenia braku drukowania od kopii.")
        fresh = self._snapshot_plan(plan.identity.model, snapshot)
        self._check_plan(plan, fresh, confirmed_serial)
        return self._commit(plan, self.profiles.get(fresh.identity), kind="restore",
                            backup_id=snapshot.backup_id)

    @staticmethod
    def _check_plan(plan, fresh, confirmed_serial):
        if (not fresh.identity.serial or confirmed_serial != fresh.identity.serial
                or replace(fresh, operation_id=plan.operation_id) != plan):
            raise ServiceError("Plan, stan lub numer seryjny zmienił się; wykonaj ponowny odczyt.")

    def _require_sim(self, expected_model):
        if (not isinstance(self.transport, Simulator) or not self.transport.simulated
                or not self.transport.lab_mode or normalize(expected_model) != "L3160"):
            raise ServiceError("Sztuczne przepełnienie dostępne wyłącznie w symulatorze laboratoryjnym L3160.")

    def preview_overflow(self, expected_model):
        self._require_sim(expected_model)
        reset = self.prepare(expected_model)
        target = dict(zip(LAB_COUNTER_ADDRESSES, LAB_FULL_VALUE.to_bytes(2, "little")))
        if not set(target).issubset(a for a, _, _ in reset.changes):
            raise ServiceError("Brak adresów syntetycznego licznika w profilu.")
        return replace(reset, changes=tuple((a, old, target.get(a, old))
                                         for a, old, _ in reset.changes))

    def overflow(self, plan, *, confirmed_serial):
        fresh = self.preview_overflow(plan.identity.model)
        self._check_plan(plan, fresh, confirmed_serial)
        return self._commit(plan, self.profiles.get(fresh.identity), kind="simulated_overflow")

    def cycle(self, expected_model, path, *, confirmed_serial):
        self._require_sim(expected_model)
        if self._identity(expected_model).serial != confirmed_serial:
            raise ServiceError("Niepotwierdzony numer seryjny symulatora.")
        snapshot = self.backup(expected_model, path)
        stages = []
        def check(stage, result=None):
            if result is not None and result.state != "memory_verified":
                raise ServiceError(f"Cykl przerwany na etapie {stage}; zachowano kopię oraz dziennik.")
            state = decode_st2(self.raw_status(expected_model))
            plan = self.prepare(expected_model)
            cells = {a: old for a, old, _ in plan.changes}
            raw = int.from_bytes(bytes(cells[a] for a in LAB_COUNTER_ADDRESSES), "little")
            stages.append({"stage": stage, "state": state["state"], "error_code": state["error_code"],
                           "synthetic_counter_pct": round(raw * 100 / LAB_FULL_VALUE, 2),
                           "operation_id": None if result is None else result.operation_id})
            return cells, state["state"]
        check("backup")
        result = self.execute(self.prepare(expected_model), absorber_serviced=True, confirmed_serial=confirmed_serial)
        _, state = check("reset", result)
        if state != "idle":
            raise ServiceError("Symulator nie potwierdził wyzerowania.")
        result = self.overflow(self.preview_overflow(expected_model), confirmed_serial=confirmed_serial)
        _, state = check("overflow", result)
        if state != "error":
            raise ServiceError("Symulator nie potwierdził sztucznego błędu.")
        result = self.execute(self.prepare(expected_model), absorber_serviced=True, confirmed_serial=confirmed_serial)
        _, state = check("reset_after_overflow", result)
        if state != "idle":
            raise ServiceError("Symulator nie potwierdził skasowania sztucznego błędu.")
        result = self.restore(self.preview_restore(expected_model, snapshot), snapshot, confirmed_serial=confirmed_serial)
        cells, _ = check("restore", result)
        if cells != dict(snapshot.cells):
            raise ServiceError("Końcowa mapa nie jest identyczna z kopią.")
        return {"simulated": True, "backup_id": snapshot.backup_id, "restored_exactly": True, "stages": stages}
