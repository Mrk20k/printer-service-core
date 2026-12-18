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
from printer_core.profiles import normalize
from .diagnostic_trace import validate as validate_failure
from .catalog import PrinterCatalog, SCHEMA_VERSION, migrate as migrate_catalog
from printer_core.protocol import read_frame, write_frame
from printer_core.status import decode_st2
from .common import (API_VERSION, ApiError, SandboxProfiles, canonical,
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
CREATE TABLE IF NOT EXISTS reservations (
 operation_id TEXT PRIMARY KEY REFERENCES operations(id),
 state TEXT NOT NULL CHECK(state IN ('held','settled','released')),
 created INTEGER NOT NULL, updated INTEGER NOT NULL,
 reason TEXT NOT NULL, verification TEXT,
 legacy INTEGER NOT NULL DEFAULT 0 CHECK(legacy IN (0,1))
);
CREATE TABLE IF NOT EXISTS orders (
 reference TEXT PRIMARY KEY, license_id TEXT NOT NULL UNIQUE REFERENCES licenses(id),
 created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS verification_sessions (
 operation_id TEXT PRIMARY KEY REFERENCES operations(id),
 verification_id TEXT NOT NULL UNIQUE,
 expires INTEGER NOT NULL
);
"""


class LicenseService:
    def __init__(self, db, *, allow_live=False, clock=time.time, prepare_ttl=600, issue_ttl=300,
                 profiles=None, hourly_prepare_limit=None):
        self.db = Path(db)
        self.allow_live = allow_live
        self.clock = clock
        self.prepare_ttl, self.issue_ttl = prepare_ttl, issue_ttl
        self.profiles = profiles
        self.hourly_prepare_limit = hourly_prepare_limit
        self.sandbox = SandboxProfiles()
        self.catalog = PrinterCatalog(self)
        self.db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(self.db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
        # Schema migration is serialized and atomic, including legacy accounting.
        with self._tx() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, SCHEMA_VERSION):
                raise ServiceError("Nieobsługiwana wersja bazy licencji.")
            if version < 2:
                for statement in SCHEMA.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                if version == 1:
                    # v1 already debited when issuing frames. Preserve balances;
                    # never charge or release a historical operation implicitly.
                    conn.execute("INSERT INTO reservations(operation_id,state,created,updated,reason,legacy) "
                                 "SELECT operation_id,'settled',created,created,'legacy_precharged',1 "
                                 "FROM ledger WHERE operation_id IS NOT NULL AND delta < 0")
            if version < 3:
                migrate_catalog(conn, self._now())
            if version < 4:
                # A diagnostic code uses the existing license ledger but has
                # no reset credits. The DB constraint also prevents top-ups.
                conn.execute("ALTER TABLE licenses ADD COLUMN diagnostic INTEGER NOT NULL DEFAULT 0 "
                             "CHECK(diagnostic IN (0,1) AND (diagnostic=0 OR (kind='live' AND credits=0)))")
            if version < 5:
                conn.execute("CREATE TABLE diagnostic_failures (id TEXT PRIMARY KEY, "
                             "license_id TEXT NOT NULL REFERENCES licenses(id), created INTEGER NOT NULL, "
                             "payload TEXT NOT NULL)")
                conn.execute("CREATE INDEX diagnostic_failures_license_created ON diagnostic_failures(license_id,created)")
                conn.execute("CREATE INDEX diagnostic_failures_created ON diagnostic_failures(created)")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.execute("CREATE INDEX IF NOT EXISTS operations_license_created ON operations(license_id,created)")

    def healthy(self):
        try:
            with contextlib.closing(self._connect()) as conn:
                conn.execute("SELECT id,diagnostic FROM licenses LIMIT 1").fetchone()
                conn.execute("SELECT model FROM printer_models LIMIT 1").fetchone()
                conn.execute("SELECT id FROM diagnostic_failures LIMIT 1").fetchone()
                return conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        except sqlite3.Error:
            return False

    def _connect(self):
        conn = sqlite3.connect(self.db.resolve().as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)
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
        if not isinstance(key, str) or not re.fullmatch(r"PSC-[SLD]-[A-Za-z0-9_-]{43}", key):
            raise ApiError(401, "Nieprawidłowy klucz licencyjny.")
        return hashlib.sha256(key.encode("ascii")).hexdigest()

    def _auth(self, conn, key, *, allow_revoked=False):
        row = conn.execute("SELECT * FROM licenses WHERE digest=?", (self._digest(key),)).fetchone()
        if row is None:
            raise ApiError(401, "Nieprawidłowy klucz licencyjny.")
        if bool(row["diagnostic"]) != key.startswith("PSC-D-"):
            raise ApiError(403, "Klucz nie jest przeznaczony dla tego trybu.")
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

    def issue_key(self, kind, credits, label="", order_ref=None):
        mode_value(kind)
        if kind == "diagnostic":
            if type(credits) is not int or credits != 0 or order_ref is not None:
                raise ServiceError("Kod diagnostyczny nie ma użyć resetu ani zamówienia.")
        else:
            self._count(credits)
        if label and not safe_text(label):
            raise ServiceError("Nieprawidłowa etykieta klucza (ASCII, maks. 128 znaków).")
        if order_ref is not None and not safe_text(order_ref):
            raise ServiceError("Nieprawidłowy identyfikator zamówienia.")
        with self._tx() as conn:
            return self._issue(conn,kind,credits,label,order_ref)

    def _issue(self, conn, kind, credits, label, order_ref):
        key = "PSC-" + {"sandbox":"S-","live":"L-","diagnostic":"D-"}[kind] + secrets.token_urlsafe(32)
        lid = uuid4().hex
        if order_ref is not None:
            existing = conn.execute("SELECT license_id FROM orders WHERE reference=?",(order_ref,)).fetchone()
            if existing:
                raise ServiceError("Zamówienie ma już kod. ID licencji: " + existing["license_id"])
        diagnostic = kind == "diagnostic"
        conn.execute("INSERT INTO licenses(id,digest,kind,credits,active,label,created,diagnostic) VALUES(?,?,?,?,?,?,?,?)",
                     (lid, self._digest(key), "live" if diagnostic else kind, credits, 1, label, self._now(), int(diagnostic)))
        self._ledger(conn, lid, None, credits, "issued_key")
        if order_ref is not None:
            conn.execute("INSERT INTO orders VALUES(?,?,?)",(order_ref,lid,self._now()))
        return {"license_id": lid, "key": key, "kind": kind, "credits": credits,
                "order_ref": order_ref}

    def topup(self, license_id, credits):
        hex_id(license_id)
        self._count(credits)
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM licenses WHERE id=?", (license_id,)).fetchone()
            if row is None or not row["active"]:
                raise ServiceError("Brak aktywnego klucza.")
            if row["diagnostic"]:
                raise ServiceError("Kod diagnostyczny nie ma użyć resetu.")
            if conn.execute("SELECT 1 FROM printer_pilots WHERE license_id=?", (license_id,)).fetchone():
                raise ServiceError("Jednorazowego kodu testu fizycznego nie można doładować.")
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
            self.catalog.cancel_license(conn,license_id)
            self._ledger(conn, license_id, None, 0, "revoked")

    def _billing(self, conn, license_id):
        row = conn.execute("SELECT credits FROM licenses WHERE id=?",(license_id,)).fetchone()
        counts = dict(conn.execute("SELECT r.state,COUNT(*) FROM reservations r JOIN operations o "
                                   "ON r.operation_id=o.id WHERE o.license_id=? GROUP BY r.state",
                                   (license_id,)).fetchall())
        return {"credits_remaining":row["credits"], "reserved_credits":counts.get("held",0),
                "spent_credits":counts.get("settled",0)}

    @staticmethod
    def _reservation(conn, op):
        return conn.execute("SELECT * FROM reservations WHERE operation_id=?", (op["id"],)).fetchone()

    def _billing_state(self, conn, op):
        row = self._reservation(conn,op)
        return row["state"] if row is not None else "none"

    def _settle(self, conn, op, decision, reason):
        reservation = self._reservation(conn,op)
        if reservation is None:
            raise ApiError(409,"Brak rezerwacji dla operacji.")
        if reservation["state"] == decision:
            return False
        if reservation["state"] != "held":
            raise ApiError(409,"Rezerwacja została już rozliczona.")
        if decision not in ("settled","released"):
            raise ValueError("Invalid settlement")
        conn.execute("UPDATE reservations SET state=?,updated=?,reason=? WHERE operation_id=?",
                     (decision,self._now(),reason,op["id"]))
        delta = 1 if decision == "released" else 0
        if delta:
            conn.execute("UPDATE licenses SET credits=credits+1 WHERE id=?", (op["license_id"],))
        self._ledger(conn, op["license_id"], op["id"], delta,
                     ("release:" if delta else "settle:")+reason)
        return True

    def _settlement_result(self, conn, op):
        reservation = self._reservation(conn, op)
        billing = reservation["state"] if reservation is not None else "none"
        return {"operation_id":op["id"],"state":"diagnostic_read" if op["mode"]=="diagnostic" and op["state"]=="no_change" else op["state"],"billing_state":billing,
                "debited":int(billing=="settled"),"reserved":int(billing=="held"),
                **self._billing(conn,op["license_id"])}

    def resolve(self, operation_id, decision, reason):
        hex_id(operation_id)
        if decision not in ("release","settle") or not isinstance(reason,str) or not reason.strip() or len(reason)>256 or any(ord(c)<32 for c in reason):
            raise ServiceError("Wymagana decyzja oraz uzasadnienie (maks. 256 znaków).")
        with self._tx() as conn:
            op = conn.execute("SELECT * FROM operations WHERE id=?",(operation_id,)).fetchone()
            if op is None:
                raise ServiceError("Nie znaleziono operacji.")
            reservation = self._reservation(conn,op)
            if reservation is None or reservation["legacy"]:
                raise ServiceError("Brak rezerwacji w nowym modelu rozliczeń.")
            if (decision=="release" and reservation["state"]=="held" and op["mode"]=="live"
                    and op["state"]=="issued" and self._now()<op["issued_expires"]):
                raise ServiceError("Plan może być jeszcze wykonywany; zaczekaj na raport lub wygaśnięcie.")
            changed = self._settle(conn,op,"released" if decision=="release" else "settled","admin:"+reason.strip())
            if changed and decision == "settle":
                self.catalog.manual_settlement(conn,op)
            return self._settlement_result(conn,op)

    def list_keys(self):
        with contextlib.closing(self._connect()) as conn:
            rows = conn.execute("SELECT l.id,CASE WHEN l.diagnostic=1 THEN 'diagnostic' ELSE l.kind END AS kind,l.credits,l.active,l.label,l.created,o.reference AS order_ref "
                                "FROM licenses l LEFT JOIN orders o ON l.id=o.license_id ORDER BY l.created DESC,l.id").fetchall()
            return [{**dict(row),**self._billing(conn,row["id"])} for row in rows]

    def list_operations(self):
        with contextlib.closing(self._connect()) as conn:
            # No raw frames or secrets stored in operations.
            return [dict(row) for row in conn.execute(
                "SELECT o.id,o.license_id,o.request_id,o.mode,o.identity,o.state,o.created,o.issued_expires,"
                "o.changed_count,o.verified_count,o.reported,r.state AS billing_state,r.reason AS billing_reason,"
                "r.verification,r.updated AS billing_updated FROM operations o LEFT JOIN reservations r "
                "ON r.operation_id=o.id ORDER BY o.created DESC,o.id LIMIT 200")]

    def balance(self, key):
        with self._tx() as conn:
            row = self._auth(conn, key)
            return {"license_id": row["id"], "kind": "diagnostic" if row["diagnostic"] else row["kind"], "credits": row["credits"],
                    **self._billing(conn,row["id"])}

    def operation(self, key, body):
        exact_fields(body,("operation_id",))
        with self._tx() as conn:
            lic=self._auth(conn,key,allow_revoked=True)
            op=self._op(conn,lic,body["operation_id"])
            return self._settlement_result(conn,op)

    def _profile(self, identity, mode):
        try:
            if mode == "sandbox":
                return self.sandbox.get(identity)
            if identity.serial.startswith("SIMULATED-"):
                raise ApiError(400,"Tryb LIVE nie obsługuje symulatora.")
            return self.catalog.profile(identity)
        except ApiError:
            raise
        except ServiceError as exc:
            raise ApiError(400, str(exc)) from exc

    def _check_live(self, conn, identity, profile, license_id):
        if not self.allow_live:
            raise ApiError(403, "Serwer nie zezwala na operacje na fizycznych drukarkach.")
        self.catalog.authorize_model(conn,identity,profile,license_id)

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
            if ("diagnostic" if license_row["diagnostic"] else license_row["kind"]) != mode:
                raise ApiError(403, "Klucz nie jest przeznaczony dla tego trybu.")
            if mode == "live" and not self.allow_live:
                raise ApiError(403, "Serwer nie zezwala na operacje na fizycznych drukarkach.")
            profile = self._profile(identity, mode)
            if mode == "live":
                self._check_live(conn,identity,profile,license_row["id"])
            row = conn.execute("SELECT * FROM operations WHERE license_id=? AND request_id=?",
                               (license_row["id"], rid)).fetchone()
            if row is not None:
                if (row["identity"] != ident_json or row["mode"] != mode
                        or row["profile"] != profile.fingerprint):
                    raise ApiError(409, "Identyfikator żądania należy do innej operacji.")
                if row["state"] not in ("prepared", "issued", "no_change"):
                    raise ApiError(409, "Operacja została zakończona.")
                if row["state"] == "issued" and self._billing_state(conn,row) != "held":
                    raise ApiError(409,"Rezerwacja została rozliczona.")
                expiry = row["issued_expires"] if row["state"] == "issued" else row["prepare_expires"]
                if self._now() >= expiry:
                    raise ApiError(410, "Operacja wygasła; sprawdź jej stan u administratora.")
            else:
                now = self._now()
                limit = (min(self.hourly_prepare_limit,120) if self.hourly_prepare_limit is not None else 120) if mode == "diagnostic" else self.hourly_prepare_limit
                if limit is not None:
                    count = conn.execute("SELECT COUNT(*) FROM operations WHERE license_id=? AND created>?",
                                         (license_row["id"], now - 3600)).fetchone()[0]
                    if count >= limit:
                        raise ApiError(429, "Zbyt wiele nowych operacji. Spróbuj ponownie później.")
                opid = uuid4().hex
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
                "debited": 0, "reserved": int(op["state"] == "issued"),
                "billing_state": "held" if op["state"] == "issued" else "none",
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
            if lic["diagnostic"]:
                raise ApiError(403,"Kod diagnostyczny nie zezwala na zapis EEPROM.")
            op = self._op(conn, lic, body["operation_id"])
            if op["mode"] == "diagnostic":
                raise ApiError(403,"Operacja diagnostyczna nie zezwala na zapis EEPROM.")
            ident, profile = self._current_profile(op)
            if op["mode"] == "live":
                self._check_live(conn,ident,profile,lic["id"])
            if body["confirm_serial"] != ident.serial or (op["mode"] == "live" and not body["absorber_serviced"]):
                raise ApiError(400, "Potwierdź numer seryjny i fizyczną obsługę absorbera.")
            observed = self._observed(body["observed"], profile)
            data = canonical(observed)
            if op["state"] in ("issued", "no_change"):
                if op["state"] == "issued" and self._billing_state(conn,op) != "held":
                    raise ApiError(409,"Rezerwacja została rozliczona.")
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
            # Prevent a new attempt on the same printer from reserving another
            # credit while an earlier operation still awaits a result.
            for held in conn.execute("SELECT o.id,o.identity FROM operations o JOIN reservations r "
                                     "ON r.operation_id=o.id WHERE o.license_id=? AND r.state='held'",
                                     (lic["id"],)):
                if json.loads(held["identity"])["serial"]==ident.serial:
                    raise ApiError(409,"Drukarka ma nierozliczoną operację: "+held["id"])
            count = sum(old != v for (_,v),old in zip(profile.reset_values,observed))
            balance = lic["credits"]
            state = "no_change"
            if count:
                if not conn.execute("UPDATE licenses SET credits=credits-1 WHERE id=? AND active=1 AND credits>0",
                                    (lic["id"],)).rowcount:
                    raise ApiError(402, "Brak kredytów.")
                balance -= 1
                state = "issued"
                conn.execute("INSERT INTO reservations(operation_id,state,created,updated,reason) "
                             "VALUES(?,'held',?,?,'write_plan_issued')",(op["id"],now,now))
                self._ledger(conn, lic["id"], op["id"], -1, "credit_reserved")
            conn.execute("UPDATE operations SET state=?,observed=?,issued_expires=?,credits_after=?,"
                         "changed_count=? WHERE id=?", (state,data,now+self.issue_ttl,balance,count,op["id"]))
            final = self._op(conn, lic, op["id"])
            return self._issued_response(final, ident, profile, observed)

    def _diagnostic_report(self, key, body):
        """Only read reports; never issue commands, settle credit or approve a model."""
        exact_fields(body, ("operation_id","state","device","observed","st2_hex"))
        with self._tx() as conn:
            lic = self._auth(conn, key)
            if not lic["diagnostic"]:
                raise ApiError(403,"Wymagany kod diagnostyczny.")
            op = self._op(conn,lic,body["operation_id"])
            if op["mode"] != "diagnostic":
                raise ApiError(403,"Nie jest to operacja diagnostyczna.")
            ident, profile = self._current_profile(op)
            if identity_from_dict(body["device"]) != ident:
                raise ApiError(409,"Drukarka zmieniła się podczas diagnostyki.")
            values = self._observed(body["observed"],profile)
            raw = body["st2_hex"]
            if not isinstance(raw,str) or not 1<=len(raw)<=16000 or not re.fullmatch(r"[a-fA-F0-9]+",raw):
                raise ApiError(400,"Nieprawidłowy status ST2.")
            try:
                status = decode_st2(bytes.fromhex(raw))
            except (ValueError,ServiceError) as exc:
                raise ApiError(400,"Nieprawidłowy status ST2.") from exc
            if not self._serial_matches(ident,status):
                raise ApiError(409,"Status nie potwierdza numeru seryjnego drukarki.")
            evidence = {"values":values,"state":status["state"],"error_code":status["error_code"]}
            encoded = canonical(evidence)
            if op["state"] == "no_change":
                if op["observed"] != encoded:
                    raise ApiError(409,"Zapisano już inny wynik diagnostyki.")
            else:
                if op["state"] != "prepared" or self._now() >= op["prepare_expires"]:
                    raise ApiError(410,"Sesja diagnostyczna wygasła.")
                conn.execute("UPDATE operations SET state='no_change',observed=?,issued_expires=prepare_expires,"
                             "changed_count=?,verified_count=0,reported=? WHERE id=?",
                             (encoded,sum(v != target for v,(_,target) in zip(values,profile.reset_values)),self._now(),op["id"]))
            row = conn.execute("SELECT * FROM printer_models WHERE model=?",(normalize(ident.model),)).fetchone()
            tested = bool(row and row["verified_profile"] == profile.fingerprint and
                          (row["verification_source"] == "legacy_lab" or row["verified_firmware"] == ident.firmware))
            published = bool(tested and row["public_enabled"] and self.allow_live)
            return {"operation_id":op["id"],"state":"diagnostic_read","reported":True,
                    "profile_tested":tested,"reset_available":published,
                    "changed_count":sum(v != target for v,(_,target) in zip(values,profile.reset_values)),
                    "printer_state":status["state"],"error_code":status["error_code"],
                    "credits_remaining":0,"debited":0,"reserved":0,"billing_state":"none"}

    def _diagnostic_failure(self, key, body):
        with self._tx() as conn:
            lic=self._auth(conn,key)
            if not lic["diagnostic"]:
                raise ApiError(403,"Wymagany kod diagnostyczny.")
            payload=validate_failure(body)
            rid=body["report_id"]
            previous=conn.execute("SELECT * FROM diagnostic_failures WHERE id=?",(rid,)).fetchone()
            if previous:
                if previous["license_id"]!=lic["id"] or previous["payload"]!=payload:
                    raise ApiError(409,"Identyfikator raportu jest już zajęty.")
                return {"report_id":rid,"stored":True}
            if body["operation_id"] is not None:
                op=self._op(conn,lic,body["operation_id"])
                if op["mode"]!="diagnostic":
                    raise ApiError(403,"Nie jest to operacja diagnostyczna.")
            now=self._now()
            if conn.execute("SELECT COUNT(*) FROM diagnostic_failures WHERE license_id=? AND created>?",
                            (lic["id"],now-3600)).fetchone()[0]>=120:
                raise ApiError(429,"Limit raportów diagnostycznych; spróbuj później.")
            conn.execute("INSERT INTO diagnostic_failures(id,license_id,created,payload) VALUES(?,?,?,?)",
                         (rid,lic["id"],now,payload))
            return {"report_id":rid,"stored":True}

    def report(self, key, body):
        if isinstance(body,dict) and body.get("state") == "diagnostic_failure":
            return self._diagnostic_failure(key,body)
        if isinstance(body,dict) and body.get("state") == "diagnostic_read":
            return self._diagnostic_report(key,body)
        exact_fields(body, ("operation_id", "state", "verified_changes","observed"))
        state, count = body["state"], body["verified_changes"]
        if state not in ("memory_verified", "interrupted", "not_attempted") or type(count) is not int:
            raise ApiError(400, "Nieprawidłowy raport.")
        with self._tx() as conn:
            lic = self._auth(conn, key, allow_revoked=True)
            if lic["diagnostic"]:
                raise ApiError(403,"Kod diagnostyczny nie zgłasza resetów.")
            op = self._op(conn, lic, body["operation_id"])
            _, profile = self._current_profile(op)
            if state == "memory_verified":
                observed = self._observed(body["observed"], profile)
                if observed != [v for _,v in profile.reset_values]:
                    raise ApiError(409,"Raport nie potwierdza pełnej mapy resetu.")
            elif body["observed"] is not None:
                raise ApiError(400,"Nieprawidłowy raport przerwania.")
            if op["state"] == state and op["verified_count"] == count:
                return {**self._settlement_result(conn,op),"reported":True}
            if (op["state"] != "issued" or self._billing_state(conn,op) != "held"
                    or not 0 <= count <= op["changed_count"]
                    or (state == "memory_verified" and count != op["changed_count"])
                    or (state == "not_attempted" and count != 0)):
                raise ApiError(409, "Raport nie odpowiada wydanej operacji.")
            conn.execute("UPDATE operations SET state=?,verified_count=?,reported=? WHERE id=?",
                         (state,count,self._now(),op["id"]))
            if op["mode"] == "sandbox":
                self._settle(conn,op,"settled" if state=="memory_verified" else "released",
                             "sandbox_"+state)
            else:
                # A client-controlled failure report is not proof that disclosed
                # write frames were unused. Keep live credit reserved, not spent.
                conn.execute("UPDATE reservations SET reason=?,updated=? WHERE operation_id=?",
                             (("restart_confirmation_required" if state=="memory_verified" else "review_required"),
                              self._now(),op["id"]))
            final=self._op(conn,lic,op["id"])
            return {**self._settlement_result(conn,final),"reported":True}

    def verification_plan(self,key,body):
        exact_fields(body,("operation_id",))
        with self._tx() as conn:
            lic=self._auth(conn,key,allow_revoked=True)
            if lic["diagnostic"]:
                raise ApiError(403,"Kod diagnostyczny nie potwierdza resetów.")
            op=self._op(conn,lic,body["operation_id"])
            if op["mode"]!="live" or self._billing_state(conn,op)!="held":
                raise ApiError(409,"Brak aktywnej rezerwacji live.")
            ident,profile=self._current_profile(op)
            plan=self._prepare_response(op,ident,profile,lic["credits"])
            session=conn.execute("SELECT * FROM verification_sessions WHERE operation_id=?",(op["id"],)).fetchone()
            now=self._now()
            if session is None or now>=session["expires"]:
                verification_id,expires=uuid4().hex,now+self.prepare_ttl
                conn.execute("INSERT INTO verification_sessions VALUES(?,?,?) ON CONFLICT(operation_id) "
                             "DO UPDATE SET verification_id=excluded.verification_id,expires=excluded.expires",
                             (op["id"],verification_id,expires))
            else:
                verification_id,expires=session["verification_id"],session["expires"]
            plan["expires_at"]=expires
            plan["verification_id"]=verification_id
            return plan

    @staticmethod
    def _serial_matches(ident, status):
        serial = status["serial_ascii"]
        if not serial:
            return False
        if serial == ident.serial:
            return True
        try:
            if bytes.fromhex(ident.serial).decode("ascii")==serial:
                return True
        except (ValueError,UnicodeError):
            pass
        # Observed on L3160: identify's SN is 18 hex characters, with
        # the first eight ASCII characters hex-encoded and the last two
        # decimal digits written literally. ST2 contains all ten ASCII
        # characters. This is a model-specific representation, not a
        # general prefix/suffix-only serial-number match.
        if (normalize(ident.model) == "L3160" and ident.manufacturer.upper() == "EPSON"
                and re.fullmatch(r"[A-Z0-9]{8}[0-9]{2}",serial)
                and re.fullmatch(r"[0-9a-fA-F]{16}[0-9]{2}",ident.serial)):
            expected = serial[:8].encode("ascii").hex() + serial[8:]
            return ident.serial.lower() == expected
        return False

    def finalize(self,key,body):
        exact_fields(body,("operation_id","verification_id","device","observed","st2_hex","restart_confirmed"))
        verification_id=hex_id(body["verification_id"])
        if body["restart_confirmed"] is not True:
            raise ApiError(400,"Potwierdź restart fizycznej drukarki.")
        with self._tx() as conn:
            lic=self._auth(conn,key,allow_revoked=True)
            if lic["diagnostic"]:
                raise ApiError(403,"Kod diagnostyczny nie potwierdza resetów.")
            op=self._op(conn,lic,body["operation_id"])
            if op["mode"]!="live":
                raise ApiError(409,"Potwierdzenie restartu dotyczy live.")
            billing=self._billing_state(conn,op)
            if billing not in ("held","settled"):
                raise ApiError(409,"Rezerwacja została zwolniona lub nie istnieje.")
            session=conn.execute("SELECT * FROM verification_sessions WHERE operation_id=?",(op["id"],)).fetchone()
            if session is None or session["verification_id"]!=verification_id:
                raise ApiError(409,"Brak zgodnej sesji weryfikacji.")
            if billing=="held" and self._now()>=session["expires"]:
                raise ApiError(410,"Sesja weryfikacji wygasła; pobierz nowy plan odczytu.")
            ident,profile=self._current_profile(op)
            if identity_from_dict(body["device"])!=ident:
                raise ApiError(409,"Inna tożsamość drukarki.")
            observed=self._observed(body["observed"],profile)
            raw=body["st2_hex"]
            if not isinstance(raw,str) or not 1<=len(raw)<=16000 or not re.fullmatch(r"[a-fA-F0-9]+",raw):
                raise ApiError(400,"Nieprawidłowy status ST2.")
            try:
                status=decode_st2(bytes.fromhex(raw))
            except (ValueError,ServiceError) as exc:
                raise ApiError(400,"Nieprawidłowy status ST2.") from exc
            success=(observed==[v for _,v in profile.reset_values]
                     and status["state"]=="idle" and status["error_code"] is None
                     and self._serial_matches(ident,status))
            if billing == "settled":
                # A response may be lost after settlement; never spend twice.
                if not success:
                    raise ApiError(409,"Operacja została rozliczona, a bieżący stan jest inny.")
                return {**self._settlement_result(conn,op),"post_restart_verified":True}
            evidence={"observed":observed,"state":status["state"],"error_code":status["error_code"],
                      "serial_matches":self._serial_matches(ident,status),
                      "restart_confirmed":True}
            conn.execute("UPDATE reservations SET verification=?,updated=?,reason=? WHERE operation_id=?",
                         (canonical(evidence),self._now(),
                          "post_restart_verified" if success else "post_restart_not_verified",op["id"]))
            if success:
                self._settle(conn,op,"settled","post_restart_verified")
                self.catalog.record_success(conn,op,ident,profile)
            return {**self._settlement_result(conn,op),"post_restart_verified":success}
