# SPDX-License-Identifier: AGPL-3.0-or-later
"""Private model registry, bound one-use pilot licenses and verification evidence.

A client-reported success is not hardware attestation. Only an administrator
may enable public use; a pilot's full post-restart verification automatically
records evidence but does not publish the profile.
"""
import json
import re

from printer_core.models import PrinterIdentity, ServiceError
from printer_core.profiles import TomlProfiles, normalize
from .common import ApiError, MAX_STEPS, safe_text

SCHEMA_VERSION = 5
# Pin the previously tested L3160 profile rather than approving whatever a
# future TOML revision happens to contain during an upgrade.
LEGACY_L3160 = "9a9872d4ab15494a6b3905171037ddccac4f5947ff8f3558c449aed652de782e"
SCHEMA = """
CREATE TABLE printer_models (
 model TEXT PRIMARY KEY, created INTEGER NOT NULL, note TEXT NOT NULL,
 verified_profile TEXT, verified_firmware TEXT, verified_at INTEGER,
 verification_source TEXT CHECK(verification_source IN ('legacy_lab','pilot')),
 public_enabled INTEGER NOT NULL DEFAULT 0 CHECK(public_enabled IN (0,1)),
 CHECK(public_enabled=0 OR verified_profile IS NOT NULL)
);
CREATE TABLE printer_pilots (
 license_id TEXT PRIMARY KEY REFERENCES licenses(id),
 model TEXT NOT NULL REFERENCES printer_models(model), serial TEXT NOT NULL,
 firmware TEXT, profile TEXT NOT NULL, created INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('active','verified','cancelled','inconclusive')),
 completed INTEGER, operation_id TEXT REFERENCES operations(id),
 CHECK((state='active' AND completed IS NULL) OR (state!='active' AND completed IS NOT NULL))
);
CREATE UNIQUE INDEX one_active_pilot_per_model ON printer_pilots(model) WHERE state='active';
CREATE TABLE printer_verifications (
 operation_id TEXT PRIMARY KEY REFERENCES operations(id),
 model TEXT NOT NULL REFERENCES printer_models(model), profile TEXT NOT NULL,
 created INTEGER NOT NULL, source TEXT NOT NULL CHECK(source IN ('pilot','live'))
);
CREATE INDEX printer_verifications_model ON printer_verifications(model,created);
"""


def migrate(conn, now):
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    conn.execute("INSERT INTO printer_models(model,created,note,verified_profile,verification_source,public_enabled) "
                 "VALUES('L3160',?,?,?,'legacy_lab',1)",
                 (now, "Dotychczasowe dopuszczenie: test zapisu EEPROM i trwałości po restarcie na L3160. "
                       "Brak dowodu wcześniejszego skasowania blokady w pełnym przepływie licencjonowanym.", LEGACY_L3160))


def model_name(value):
    if not isinstance(value, str):
        raise ServiceError("Podaj model drukarki.")
    value = normalize(value)
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9 ._+/()\-]{0,63}", value) or not safe_text(value,64):
        raise ServiceError("Nieprawidłowy model (maks. 64 znaki ASCII).")
    return value


def valid_note(value):
    if not isinstance(value, str):
        raise ServiceError("Nieprawidłowa notatka.")
    value = value.strip()
    if len(value)>500 or any(ord(c)<32 or ord(c)==127 for c in value):
        raise ServiceError("Notatka: maks. 500 znaków, bez znaków sterujących.")
    return value


def checked_profile(repository, identity):
    """Existing hardware profile, never create a reset map from a user's text."""
    profile = repository.get(identity)
    if (profile.completion_review or profile.completion_masks
            or not 1 <= len(profile.reset_values) <= MAX_STEPS):
        raise ServiceError("Profil wymaga dodatkowej weryfikacji.")
    if normalize(profile.model) != normalize(identity.model):
        raise ServiceError("Profil nie odpowiada modelowi drukarki.")
    return profile


class PrinterCatalog:
    def __init__(self, service):
        self.service = service

    @property
    def repository(self):
        if self.service.profiles is None:
            self.service.profiles = TomlProfiles()
        return self.service.profiles

    def profile(self, identity):
        return checked_profile(self.repository, identity)

    @staticmethod
    def _row(conn, model):
        row = conn.execute("SELECT * FROM printer_models WHERE model=?", (model,)).fetchone()
        if row is None:
            raise ServiceError("Nie znaleziono modelu w katalogu.")
        return row

    @staticmethod
    def _active_pilot(conn, model):
        return conn.execute("SELECT * FROM printer_pilots WHERE model=? AND state='active'", (model,)).fetchone()

    @staticmethod
    def _held_pilot(conn, model):
        return conn.execute("SELECT 1 FROM printer_pilots p JOIN operations o ON o.license_id=p.license_id "
                            "JOIN reservations r ON r.operation_id=o.id WHERE p.model=? AND r.state='held' LIMIT 1",
                            (model,)).fetchone() is not None

    def add(self, model, note=""):
        model, note = model_name(model), valid_note(note)
        with self.service._tx() as conn:
            if conn.execute("SELECT 1 FROM printer_models WHERE model=?", (model,)).fetchone():
                raise ServiceError("Model jest już dodany do katalogu.")
            conn.execute("INSERT INTO printer_models(model,created,note) VALUES(?,?,?)",
                         (model,self.service._now(),note))
        return model

    def start_pilot(self, model, serial, firmware=""):
        model = model_name(model)
        serial = serial.strip() if isinstance(serial,str) else ""
        firmware = firmware.strip() if isinstance(firmware,str) else ""
        if not safe_text(serial) or serial.startswith("SIMULATED-") or (firmware and not safe_text(firmware)):
            raise ServiceError("Podaj dokładny numer seryjny i, jeśli odczytano, firmware drukarki.")
        identity = PrinterIdentity(model,serial,firmware=firmware or None)
        with self.service._tx() as conn:
            row = self._row(conn,model)
            if row["public_enabled"]:
                raise ServiceError("Najpierw wstrzymaj publiczne resetowanie tego modelu.")
            if self._active_pilot(conn,model):
                raise ServiceError("Model ma już aktywny test. Najpierw go zakończ lub anuluj.")
            if self._held_pilot(conn,model):
                raise ServiceError("Najpierw rozpatrz nierozliczoną operację poprzedniego testu.")
            profile = self.profile(identity)
            key = self.service._issue(conn,"live",1,"PILOT: " + model,None)
            conn.execute("INSERT INTO printer_pilots(license_id,model,serial,firmware,profile,created,state) "
                         "VALUES(?,?,?,?,?,?,'active')",
                         (key["license_id"],model,serial,identity.firmware,profile.fingerprint,self.service._now()))
            return key

    def cancel_pilot(self, model):
        model = model_name(model)
        with self.service._tx() as conn:
            self._row(conn,model)
            pilot = self._active_pilot(conn,model)
            if not pilot:
                raise ServiceError("Ten model nie ma aktywnego testu.")
            self.cancel_license(conn,pilot["license_id"])
            conn.execute("UPDATE licenses SET active=0 WHERE id=?",(pilot["license_id"],))
            self.service._ledger(conn,pilot["license_id"],None,0,"pilot_cancelled")

    def cancel_license(self, conn, license_id):
        conn.execute("UPDATE printer_pilots SET state='cancelled',completed=? WHERE license_id=? AND state='active'",
                     (self.service._now(),license_id))

    def manual_settlement(self, conn, op):
        conn.execute("UPDATE printer_pilots SET state='inconclusive',completed=?,operation_id=? "
                     "WHERE license_id=? AND state='active'",(self.service._now(),op["id"],op["license_id"]))

    def set_public(self, model, enabled):
        model = model_name(model)
        if type(enabled) is not bool:
            raise ServiceError("Nieprawidłowa decyzja.")
        with self.service._tx() as conn:
            row = self._row(conn,model)
            if enabled:
                if self._active_pilot(conn,model):
                    raise ServiceError("Zakończ test przed dopuszczeniem sprzedaży.")
                if self._held_pilot(conn,model):
                    raise ServiceError("Najpierw rozpatrz nierozliczoną operację testu.")
                profile = self.profile(PrinterIdentity(model,"CATALOG",firmware=row["verified_firmware"]))
                if row["verified_profile"] != profile.fingerprint:
                    raise ServiceError("Profil nie ma aktualnego potwierdzenia po restarcie.")
            conn.execute("UPDATE printer_models SET public_enabled=? WHERE model=?",(int(enabled),model))

    def authorize_model(self, conn, identity, profile, license_id):
        """Every new read/write plan checks exact fingerprint and pilot scope."""
        model = normalize(identity.model)
        pilot = conn.execute("SELECT * FROM printer_pilots WHERE license_id=?",(license_id,)).fetchone()
        if pilot is not None:
            if (pilot["state"] != "active" or pilot["model"] != model
                    or pilot["serial"] != identity.serial or pilot["firmware"] != identity.firmware
                    or pilot["profile"] != profile.fingerprint):
                raise ApiError(403,"Klucz testu fizycznego jest przypisany do innej drukarki lub test został zakończony.")
            return
        row = conn.execute("SELECT * FROM printer_models WHERE model=?",(model,)).fetchone()
        if row is None or not row["public_enabled"] or row["verified_profile"] != profile.fingerprint:
            raise ApiError(400,"Model nie znajduje się na liście zweryfikowanych profili live dopuszczonych do sprzedaży.")
        # Preserve the existing L3160 lab admission; all new pilots are scoped
        # to their actual firmware value (including the unknown/None case).
        if row["verification_source"] != "legacy_lab" and row["verified_firmware"] != identity.firmware:
            raise ApiError(400,"Profil wymaga dodatkowej weryfikacji firmware.")

    def record_success(self, conn, op, identity, profile):
        """Called in the same transaction as successful post-restart settlement.

        A lost/interrupted pre-restart report may legitimately be settled, but
        cannot establish enough evidence for a new compatibility approval.
        """
        model = normalize(identity.model)
        pilot = conn.execute("SELECT * FROM printer_pilots WHERE license_id=?",(op["license_id"],)).fetchone()
        full = (op["state"] == "memory_verified" and op["changed_count"] is not None
                and op["changed_count"] > 0 and op["verified_count"] == op["changed_count"])
        now = self.service._now()
        if pilot is not None:
            if (pilot["state"] != "active" or pilot["model"] != model or pilot["serial"] != identity.serial
                    or pilot["firmware"] != identity.firmware or pilot["profile"] != profile.fingerprint):
                return
            conn.execute("UPDATE printer_pilots SET state=?,completed=?,operation_id=? WHERE license_id=?",
                         ("verified" if full else "inconclusive",now,op["id"],pilot["license_id"]))
            if not full:
                return
            conn.execute("UPDATE printer_models SET verified_profile=?,verified_firmware=?,verified_at=?,"
                         "verification_source='pilot',public_enabled=0 WHERE model=?",
                         (profile.fingerprint,identity.firmware,now,model))
        elif not full:
            return
        if conn.execute("SELECT 1 FROM printer_models WHERE model=?",(model,)).fetchone():
            conn.execute("INSERT OR IGNORE INTO printer_verifications VALUES(?,?,?,?,?)",
                         (op["id"],model,profile.fingerprint,now,"pilot" if pilot is not None else "live"))

    def view(self, conn):
        """Single read transaction given by the admin renderer; no secrets/frames."""
        rows = []
        for row in conn.execute("SELECT m.*, (SELECT count(*) FROM printer_verifications v WHERE v.model=m.model) "
                                "AS successes FROM printer_models m ORDER BY m.model"):
            r = dict(row)
            try:
                p = self.profile(PrinterIdentity(r["model"],"CATALOG",firmware=r["verified_firmware"]))
                r["current_profile"] = p.fingerprint
                r["profile_info"] = "Profil dostępny"
            except ServiceError as exc:
                r["current_profile"] = None
                r["profile_info"] = str(exc)
            pilot = self._active_pilot(conn,r["model"])
            r["pilot"] = dict(pilot) if pilot else None
            r["verified_current"] = bool(r["current_profile"] and r["current_profile"] == r["verified_profile"])
            r["public_current"] = r["verified_current"] and bool(r["public_enabled"])
            # Model status describes the current preset, not historical evidence.
            # A changed preset is treated as added; the successful test history
            # and separate access gate remain intact.
            r["status"] = "pilot" if pilot else "verified" if r["verified_current"] else "added"
            rows.append(r)
        recent = [dict(x) for x in conn.execute(
            "SELECT v.*,o.identity FROM printer_verifications v JOIN operations o ON o.id=v.operation_id "
            "ORDER BY v.created DESC,v.operation_id LIMIT 50")]
        for r in recent:
            r["identity"] = json.loads(r["identity"])
        pilots = [dict(x) for x in conn.execute(
            "SELECT model,serial,firmware,state,created,completed,operation_id FROM printer_pilots "
            "ORDER BY created DESC,license_id LIMIT 50")]
        return rows,recent,pilots
