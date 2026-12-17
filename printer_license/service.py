# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transactional SQLite license ledger and server-only command generator."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from uuid import uuid4

from printer_core.models import ServiceError
from printer_core.profiles import TomlProfiles, normalize
from printer_core.protocol import read_frame, write_frame
from .common import (API_VERSION, MAX_STEPS, ApiError, SandboxProfiles, canonical,
                     exact_fields, hex_id, identity_from_dict, identity_dict,
                     mode_value, safe_text)

SCHEMA = """
CREATE TABLE IF NOT EXISTS licenses (
 id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL CHECK(kind IN ('sandbox','live')),
 credits INTEGER NOT NULL CHECK(credits >= 0),
 active INTEGER NOT NULL CHECK(active IN (0,1)),
 label TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS operations (
 id TEXT PRIMARY KEY, license_id TEXT NOT NULL REFERENCES licenses(id),
 request_id TEXT NOT NULL, identity TEXT NOT NULL, mode TEXT NOT NULL,
 profile TEXT NOT NULL, created INTEGER NOT NULL, prepare_expires INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('prepared','issued','no_change','memory_verified','interrupted','not_attempted')),
 observed TEXT, issued_expires INTEGER, credits_after INTEGER, changed_count INTEGER,
 verified_count INTEGER, reported INTEGER,
 UNIQUE(license_id,request_id)
);
CREATE TABLE IF NOT EXISTS ledger (
 id INTEGER PRIMARY KEY, license_id TEXT NOT NULL REFERENCES licenses(id),
 operation_id TEXT REFERENCES operations(id), delta INTEGER NOT NULL,
 reason TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_debit_per_operation
 ON ledger(operation_id) WHERE operation_id IS NOT NULL AND delta < 0;
PRAGMA user_version=1;
"""


class LicenseService:
    def __init__(self, db, *, allow_live=False, clock=time.time, prepare_ttl=600, issue_ttl=300,
                 profiles=None):
        self.db = Path(db)
        self.allow_live = allow_live
        self.clock = clock
        self.prepare_ttl, self.issue_ttl = prepare_ttl, issue_ttl
        self.profiles = profiles
        self.sandbox = SandboxProfiles()
        self.db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(self.db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
        with contextlib.closing(self._connect()) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ServiceError("Nieobsługiwana wersja bazy licencji.")
            conn.executescript(SCHEMA)

    def _connect(self):
        conn = sqlite3.connect(self.db, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    @contextlib.contextmanager
    def _tx(self):
        with contextlib.closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def _now(self):
        return int(self.clock())

    @staticmethod
    def _digest(key):
        if not isinstance(key, str) or not re.fullmatch(r"PSC-[SL]-[A-Za-z0-9_-]{43}", key):
            raise ApiError(401, "Nieprawidłowy klucz licencyjny.")
        return hashlib.sha256(key.encode("ascii")).hexdigest()

    def _auth(self, conn, key, *, allow_revoked=False):
        row = conn.execute("SELECT * FROM licenses WHERE digest=?", (self._digest(key),)).fetchone()
        if row is None:
            raise ApiError(401, "Nieprawidłowy klucz licencyjny.")
        if not row["active"] and not allow_revoked:
            raise ApiError(403, "Klucz został zdezaktywowany.")
        return row

    def _ledger(self, conn, license_id, operation_id, delta, reason):
        conn.execute("INSERT INTO ledger(license_id,operation_id,delta,reason,created) VALUES(?,?,?,?,?)",
                     (license_id, operation_id, delta, reason, self._now()))

    @staticmethod
    def _count(credits):
        if type(credits) is not int or not 1 <= credits <= 100000:
            raise ServiceError("Liczba kredytów musi wynosić 1–100000.")

    def issue_key(self, kind, credits, label=""):
        mode_value(kind)
        self._count(credits)
        if label and not safe_text(label):
            raise ServiceError("Nieprawidłowa etykieta klucza (ASCII, maks. 128 znaków).")
        key = "PSC-" + ("S-" if kind == "sandbox" else "L-") + secrets.token_urlsafe(32)
        lid = uuid4().hex
        with self._tx() as conn:
            conn.execute("INSERT INTO licenses VALUES(?,?,?,?,?,?,?)",
                         (lid, self._digest(key), kind, credits, 1, label, self._now()))
            self._ledger(conn, lid, None, credits, "issued_key")
        return {"license_id": lid, "key": key, "kind": kind, "credits": credits}

    def topup(self, license_id, credits):
        hex_id(license_id)
        self._count(credits)
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM licenses WHERE id=?", (license_id,)).fetchone()
            if row is None or not row["active"]:
                raise ServiceError("Brak aktywnego klucza.")
            if row["credits"] + credits > 1000000:
                raise ServiceError("Przekroczono limit salda.")
            conn.execute("UPDATE licenses SET credits=credits+? WHERE id=?", (credits, license_id))
            self._ledger(conn, license_id, None, credits, "manual_topup")
            return {"license_id": license_id, "credits": row["credits"] + credits}

    def revoke(self, license_id):
        hex_id(license_id)
        with self._tx() as conn:
            if not conn.execute("UPDATE licenses SET active=0 WHERE id=?", (license_id,)).rowcount:
                raise ServiceError("Nie znaleziono klucza.")
            self._ledger(conn, license_id, None, 0, "revoked")

    def list_keys(self):
        with contextlib.closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute(
                "SELECT id,kind,credits,active,label,created FROM licenses ORDER BY created DESC,id")]

    def list_operations(self):
        with contextlib.closing(self._connect()) as conn:
            # No raw frames or secrets stored in operations.
            return [dict(row) for row in conn.execute(
                "SELECT id,license_id,request_id,mode,identity,state,created,issued_expires,"
                "changed_count,verified_count,reported FROM operations ORDER BY created DESC,id LIMIT 200")]

    def balance(self, key):
        with contextlib.closing(self._connect()) as conn:
            row = self._auth(conn, key)
            return {"license_id": row["id"], "kind": row["kind"], "credits": row["credits"]}

    def _profile(self, identity, mode):
        try:
            if mode == "sandbox":
                return self.sandbox.get(identity)
            if not self.allow_live:
                raise ApiError(403, "Serwer nie zezwala na operacje na fizycznych drukarkach.")
            # This is the one hardware model with a confirmed persistent write.
            if normalize(identity.model) != "L3160" or identity.serial.startswith("SIMULATED-"):
                raise ApiError(400, "Model nie znajduje się na liście zweryfikowanych profili live.")
            if self.profiles is None:
                self.profiles = TomlProfiles()
            profile = self.profiles.get(identity)
            if (profile.completion_review or profile.completion_masks
                    or not 1 <= len(profile.reset_values) <= MAX_STEPS):
                raise ApiError(400, "Profil wymaga dodatkowej weryfikacji.")
            return profile
        except ApiError:
            raise
        except ServiceError as exc:
            raise ApiError(400, str(exc)) from exc

    def _op(self, conn, license_row, operation_id):
        hex_id(operation_id)
        row = conn.execute("SELECT * FROM operations WHERE id=? AND license_id=?",
                           (operation_id, license_row["id"])).fetchone()
        if row is None:
            raise ApiError(404, "Nie znaleziono operacji dla tego klucza.")
        return row

    def _current_profile(self, op):
        ident = identity_from_dict(json.loads(op["identity"]))
        profile = self._profile(ident, op["mode"])
        if profile.fingerprint != op["profile"]:
            raise ApiError(409, "Profil zmienił się. Operacja wymaga przeglądu.")
        return ident, profile

    def _prepare_response(self, row, identity, profile, credits):
        return {"api_version": API_VERSION, "operation_id": row["id"],
                "request_id": row["request_id"], "mode": row["mode"], "state": row["state"],
                "device": identity_dict(identity), "profile": profile.fingerprint,
                "expires_at": row["prepare_expires"], "credits_remaining": credits,
                "read_width": profile.read_width, "write_width": profile.write_width,
                "steps": [{"address": a, "target": v, "read_frame": read_frame(profile,a).hex()}
                          for a,v in profile.reset_values]}

    def prepare(self, key, body):
        exact_fields(body, ("request_id", "mode", "device"))
        rid = hex_id(body["request_id"])
        mode = mode_value(body["mode"])
        identity = identity_from_dict(body["device"])
        ident_json = canonical(identity_dict(identity))
        with self._tx() as conn:
            license_row = self._auth(conn, key)
            if license_row["kind"] != mode:
                raise ApiError(403, "Klucz nie jest przeznaczony dla tego trybu.")
            profile = self._profile(identity, mode)
            row = conn.execute("SELECT * FROM operations WHERE license_id=? AND request_id=?",
                               (license_row["id"], rid)).fetchone()
            if row is not None:
                if (row["identity"] != ident_json or row["mode"] != mode
                        or row["profile"] != profile.fingerprint):
                    raise ApiError(409, "Identyfikator żądania należy do innej operacji.")
                if row["state"] not in ("prepared", "issued", "no_change"):
                    raise ApiError(409, "Operacja została zakończona.")
                expiry = row["issued_expires"] if row["state"] == "issued" else row["prepare_expires"]
                if self._now() >= expiry:
                    raise ApiError(410, "Operacja wygasła; sprawdź jej stan u administratora.")
            else:
                opid = uuid4().hex
                now = self._now()
                conn.execute("INSERT INTO operations(id,license_id,request_id,identity,mode,profile,"
                             "created,prepare_expires,state) VALUES(?,?,?,?,?,?,?,?, 'prepared')",
                             (opid, license_row["id"], rid, ident_json, mode, profile.fingerprint,
                              now, now + self.prepare_ttl))
                row = self._op(conn, license_row, opid)
            return self._prepare_response(row, identity, profile, license_row["credits"])

    @staticmethod
    def _observed(values, profile):
        if not isinstance(values, list) or len(values) != len(profile.reset_values):
            raise ApiError(400, "Brak pełnego odczytu mapy EEPROM.")
        result = []
        for item, (addr, _) in zip(values, profile.reset_values):
            exact_fields(item, ("address", "value"))
            if (type(item["address"]) is not int or item["address"] != addr
                    or type(item["value"]) is not int or not 0 <= item["value"] <= 255):
                raise ApiError(400, "Nieprawidłowa mapa odczytu EEPROM.")
            result.append(item["value"])
        return result

    @staticmethod
    def _issued_response(op, ident, profile, observed):
        return {"api_version": API_VERSION, "operation_id": op["id"], "mode": op["mode"],
                "device": identity_dict(ident), "profile": profile.fingerprint,
                "state": op["state"], "expires_at": op["issued_expires"],
                "debited": 1 if op["state"] == "issued" else 0,
                "credits_remaining": op["credits_after"],
                "steps": [{"address": a, "before": old, "after": v,
                           "write_frame": write_frame(profile,a,v).hex() if old != v else None}
                          for (a,v),old in zip(profile.reset_values, observed)]}

    def authorize(self, key, body):
        exact_fields(body, ("operation_id", "observed", "confirm_serial", "absorber_serviced"))
        if type(body["absorber_serviced"]) is not bool:
            raise ApiError(400, "Wymagane jawne potwierdzenie.")
        with self._tx() as conn:
            lic = self._auth(conn, key)
            op = self._op(conn, lic, body["operation_id"])
            ident, profile = self._current_profile(op)
            if body["confirm_serial"] != ident.serial or (op["mode"] == "live" and not body["absorber_serviced"]):
                raise ApiError(400, "Potwierdź numer seryjny i fizyczną obsługę absorbera.")
            observed = self._observed(body["observed"], profile)
            data = canonical(observed)
            if op["state"] in ("issued", "no_change"):
                if op["observed"] != data:
                    raise ApiError(409, "Operacja została już autoryzowana z innym stanem EEPROM.")
                if self._now() >= op["issued_expires"]:
                    raise ApiError(410, "Autoryzacja wygasła; skontaktuj się z administratorem.")
                return self._issued_response(op, ident, profile, observed)
            if op["state"] != "prepared":
                raise ApiError(409, "Operacja została już zakończona.")
            now = self._now()
            if now >= op["prepare_expires"]:
                raise ApiError(410, "Plan odczytu wygasł.")
            count = sum(old != v for (_,v),old in zip(profile.reset_values,observed))
            balance = lic["credits"]
            state = "no_change"
            if count:
                if not conn.execute("UPDATE licenses SET credits=credits-1 WHERE id=? AND active=1 AND credits>0",
                                    (lic["id"],)).rowcount:
                    raise ApiError(402, "Brak kredytów.")
                balance -= 1
                state = "issued"
                self._ledger(conn, lic["id"], op["id"], -1, "write_plan_issued")
            conn.execute("UPDATE operations SET state=?,observed=?,issued_expires=?,credits_after=?,"
                         "changed_count=? WHERE id=?", (state,data,now+self.issue_ttl,balance,count,op["id"]))
            final = self._op(conn, lic, op["id"])
            return self._issued_response(final, ident, profile, observed)

    def report(self, key, body):
        exact_fields(body, ("operation_id", "state", "verified_changes"))
        state, count = body["state"], body["verified_changes"]
        if state not in ("memory_verified", "interrupted", "not_attempted") or type(count) is not int:
            raise ApiError(400, "Nieprawidłowy raport.")
        with self._tx() as conn:
            lic = self._auth(conn, key, allow_revoked=True)
            op = self._op(conn, lic, body["operation_id"])
            if op["state"] == state and op["verified_count"] == count:
                return {"operation_id": op["id"], "state": state, "reported": True}
            if (op["state"] != "issued" or not 0 <= count <= op["changed_count"]
                    or (state == "memory_verified" and count != op["changed_count"])
                    or (state == "not_attempted" and count != 0)):
                raise ApiError(409, "Raport nie odpowiada wydanej operacji.")
            conn.execute("UPDATE operations SET state=?,verified_count=?,reported=? WHERE id=?",
                         (state,count,self._now(),op["id"]))
            return {"operation_id": op["id"], "state": state, "reported": True}
