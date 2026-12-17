# SPDX-License-Identifier: AGPL-3.0-or-later
"""Business logic: no GUI, no SQL, no network configuration."""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from uuid import uuid4
from .models import PrinterIdentity, ProfileRepository, Transport, Journal, ServiceError
from .protocol import read_frame, write_frame, parse_read, parse_write, command
from .profiles import normalize

@dataclass(frozen=True)
class ResetPlan:
    operation_id: str
    identity: PrinterIdentity
    profile_fingerprint: str
    changes: tuple[tuple[int, int, int], ...]  # address, before, after
    completion_review: bool
    simulated: bool

@dataclass(frozen=True)
class ResetResult:
    operation_id: str
    state: str
    verified_changes: int
    target_cells: int
    restart_required: bool
    error: str | None = None

def now():
    return datetime.now(timezone.utc).isoformat()

class ResetEngine:
    def __init__(self, transport: Transport, profiles: ProfileRepository, journal: Journal):
        self.transport, self.profiles, self.journal = transport, profiles, journal

    def _identity(self, expected_model):
        ident = self.transport.identify()
        if normalize(ident.model) != normalize(expected_model):
            raise ServiceError("Wykryty model nie odpowiada modelowi wybranemu: " + ident.model)
        return ident

    def _read(self, profile, address):
        return parse_read(self.transport.exchange(read_frame(profile, address)), address, profile.read_width)

    def prepare(self, expected_model) -> ResetPlan:
        ident = self._identity(expected_model)
        prof = self.profiles.get(ident)
        changes = [(a, self._read(prof, a), v) for a, v in prof.reset_values]
        for a, mask in prof.completion_masks:
            old = self._read(prof, a)
            changes.append((a, old, old & mask))
        return ResetPlan(uuid4().hex, ident, prof.fingerprint, tuple(changes),
                         prof.completion_review, self.transport.simulated)

    def execute(self, plan: ResetPlan, *, absorber_serviced: bool, confirmed_serial: str) -> ResetResult:
        # The caller (CLI/API/UI) must collect explicit user confirmation.
        if not absorber_serviced:
            raise ServiceError("Potwierdź wymianę lub obsługę fizycznego absorbera.")
        ident = self._identity(plan.identity.model)
        if not ident.serial or confirmed_serial != ident.serial or ident != plan.identity:
            raise ServiceError("Tożsamość urządzenia jest niepotwierdzona lub zmieniła się.")
        prof = self.profiles.get(ident)
        if prof.fingerprint != plan.profile_fingerprint or self.transport.simulated != plan.simulated:
            raise ServiceError("Profil lub transport zmienił się od przygotowania planu.")
        if prof.completion_review and not self.transport.simulated:
            raise ServiceError("Profil wymaga weryfikacji etapu końcowego dla firmware; zapis zablokowany.")
        expected = tuple((a,v) for a,v in prof.reset_values)
        actual = tuple((a,v) for a,_,v in plan.changes[:len(expected)])
        if actual != expected or len(plan.changes) != len(expected)+len(prof.completion_masks):
            raise ServiceError("Plan nie odpowiada zatwierdzonej mapie.")
        for (addr, mask), (a, old, val) in zip(prof.completion_masks, plan.changes[len(expected):]):
            if a != addr or val != (old & mask):
                raise ServiceError("Nieprawidłowy etap końcowy.")
        for a, old, _ in plan.changes:
            if self._read(prof, a) != old:
                raise ServiceError("Pamięć zmieniła się od przygotowania planu; ponów odczyt.")
        return self._commit(plan, prof, kind="reset")

    def _commit(self, plan, prof, *, kind, backup_id=None):
        """Internal common writer. Only call after operation-specific validation."""
        ident = plan.identity
        if prof.fingerprint != plan.profile_fingerprint or self.transport.simulated != plan.simulated:
            raise ServiceError("Profil lub transport zmienił się przed zapisem.")
        record = {"event":"prepared", "time":now(), "identity":asdict(ident),
                  "kind":kind, "backup_id":backup_id,
                  "profile":plan.profile_fingerprint, "simulated":plan.simulated,
                  "changes":[{"address":a,"before":old,"after":v} for a,old,v in plan.changes]}
        # Persist the backup BEFORE the first write. Failure here means no writes.
        self.journal.create(plan.operation_id, record)
        verified = 0
        try:
            for a, old, value in plan.changes:
                if old == value:
                    continue
                self.journal.append(plan.operation_id, {"event":"write_intent","time":now(),"address":a})
                # Never retry writes blindly. A timeout may mean the write succeeded.
                parse_write(self.transport.exchange(write_frame(prof, a, value)))
                if self._read(prof, a) != value:
                    raise ServiceError("Odczyt po zapisie nie potwierdził wartości.")
                verified += 1
                self.journal.append(plan.operation_id, {"event":"verified","time":now(),"address":a})
            for a, _, value in plan.changes:
                if self._read(prof,a) != value:
                    raise ServiceError("Końcowa weryfikacja pamięci nie powiodła się.")
            self.journal.append(plan.operation_id, {"event":"memory_verified","time":now()})
            return ResetResult(plan.operation_id,"memory_verified",verified,len(plan.changes),True)
        except Exception as exc:
            # Stop immediately. Re-reading and recovery are explicit, not blind rollback.
            try:
                self.journal.append(plan.operation_id, {"event":"interrupted","time":now(),
                                   "error":type(exc).__name__})
            except OSError:
                pass
            return ResetResult(plan.operation_id,"interrupted",verified,len(plan.changes),False,
                               "Operacja przerwana; przed kolejnym zapisem sprawdź pamięć i dziennik. "+type(exc).__name__)

    def raw_status(self, expected_model):
        self._identity(expected_model)
        return self.transport.exchange(command(b"st", b"\x01"))
