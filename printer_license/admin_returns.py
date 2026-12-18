# SPDX-License-Identifier: AGPL-3.0-or-later
"""Manual order-return bookkeeping. Not a payment or credit settlement API.

The additive admin-only table is shared with the current API database.
Blocking a returned license uses the existing active flag atomically; held
reservations and completed reset history are never changed by this workflow.
"""
from printer_core.models import ServiceError
from .common import hex_id
from .catalog import SCHEMA_VERSION


SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_returns (
    license_id TEXT PRIMARY KEY REFERENCES licenses(id),
    state TEXT NOT NULL CHECK(state IN ('pending','completed')),
    reason TEXT NOT NULL,
    created INTEGER NOT NULL,
    completed INTEGER,
    completion_note TEXT,
    CHECK((state='pending' AND completed IS NULL AND completion_note IS NULL)
        OR (state='completed' AND completed IS NOT NULL AND completion_note IS NOT NULL))
)
"""


def note(value, *, required):
    if not isinstance(value, str):
        raise ServiceError("Nieprawidłowa notatka.")
    value = value.strip()
    if (required and not value) or len(value) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ServiceError("Podaj notatkę (maks. 500 znaków, bez znaków sterujących).")
    return value


class AdminReturns:
    def __init__(self, service):
        self.service = service
        with service._tx() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise ServiceError("Nieobsługiwana baza licencji.")
            db.execute(SCHEMA)

    def request(self, license_id, reason):
        hex_id(license_id)
        reason = note(reason, required=True)
        s = self.service
        with s._tx() as db:
            row = db.execute("SELECT id,active,diagnostic FROM licenses WHERE id=?", (license_id,)).fetchone()
            if row is None:
                raise ServiceError("Nie znaleziono licencji.")
            if row["diagnostic"]:
                raise ServiceError("Kod diagnostyczny nie jest zamówieniem klienta.")
            if db.execute("SELECT 1 FROM printer_pilots WHERE license_id=?", (license_id,)).fetchone():
                raise ServiceError("Kod testu fizycznego nie jest zamówieniem klienta.")
            if db.execute("SELECT 1 FROM admin_returns WHERE license_id=?", (license_id,)).fetchone():
                raise ServiceError("Licencja ma już zgłoszenie zwrotu.")
            db.execute("INSERT INTO admin_returns(license_id,state,reason,created) VALUES(?,'pending',?,?)",
                       (license_id,reason,s._now()))
            # Same transaction as the return: old API cannot authorize new writes
            # after this commits. Previously issued commands can't be recalled.
            db.execute("UPDATE licenses SET active=0 WHERE id=?", (license_id,))
            s._ledger(db, license_id, None, 0, "return_requested")

    def complete(self, license_id, completion_note):
        hex_id(license_id)
        completion_note = note(completion_note, required=False)
        s = self.service
        with s._tx() as db:
            row = db.execute("SELECT state FROM admin_returns WHERE license_id=?", (license_id,)).fetchone()
            if row is None:
                raise ServiceError("Brak zgłoszenia zwrotu.")
            if row["state"] != "pending":
                raise ServiceError("Zwrot został już oznaczony jako zrealizowany.")
            db.execute("UPDATE admin_returns SET state='completed',completed=?,completion_note=? WHERE license_id=?",
                       (s._now(),completion_note,license_id))
            s._ledger(db, license_id, None, 0, "return_completed")
