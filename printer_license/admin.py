# SPDX-License-Identifier: AGPL-3.0-or-later
"""Private, localhost-only administration UI; never mounted in the customer API."""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
import time
from urllib.parse import parse_qs

from printer_core.models import ServiceError
from .service import LicenseService
from .catalog import SCHEMA_VERSION
from .admin_returns import AdminReturns
from . import admin_views as views

PORT = 8765
HOSTS = {"127.0.0.1:8765", "localhost:8765"}
COOKIE = "psc_admin_session"
IDLE = 1800
LIFETIME = 28800


def password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=65536, r=8, p=2, maxmem=128*1024*1024)


def password_record(password):
    if not 14 <= len(password) <= 256:
        raise ValueError("Hasło musi mieć 14–256 znaków.")
    salt = secrets.token_bytes(32)
    return {"version": 1, "salt": salt.hex(), "hash": password_hash(password, salt).hex()}


def load_record(path):
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    if (set(record) != {"version", "salt", "hash"} or record["version"] != 1
            or len(bytes.fromhex(record["salt"])) != 32 or len(bytes.fromhex(record["hash"])) != 64):
        raise ValueError("Nieprawidłowy plik hasła.")
    return record


def set_password(path):
    if not os.isatty(0):
        raise ValueError("Ustaw hasło w interaktywnym terminalu.")
    password = getpass.getpass("Nowe hasło administratora (min. 14 znaków): ")
    if password != getpass.getpass("Powtórz hasło: "):
        raise ValueError("Hasła nie są identyczne.")
    record = password_record(password)
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as file:
        tmp = Path(file.name)
        try:
            os.fchmod(file.fileno(), 0o600)
            json.dump(record, file)
            file.flush()
            os.fsync(file.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    print("Zapisano skrót hasła. Zrestartuj usługę panelu, jeśli jest uruchomiona.")


class Sessions:
    def __init__(self, record, clock=time.monotonic):
        self.record, self.clock = record, clock
        self.lock = threading.RLock()
        self.items = {}
        self.failures = []

    def _prune(self):
        now = self.clock()
        for token, session in list(self.items.items()):
            if now-session["last"] >= IDLE or now-session["created"] >= LIFETIME:
                del self.items[token]
        self.failures = [t for t in self.failures if now-t < 300]

    def get(self, token):
        with self.lock:
            self._prune()
            if token not in self.items:
                return None
            self.items[token]["last"] = self.clock()
            return dict(self.items[token])

    def new(self, authenticated=False):
        with self.lock:
            self._prune()
            if len(self.items) >= 64:
                del self.items[min(self.items, key=lambda x:self.items[x]["last"])]
            token = secrets.token_urlsafe(32)
            now = self.clock()
            session = {"csrf": secrets.token_urlsafe(32), "auth": authenticated, "last": now, "created": now}
            self.items[token] = session
            return token, dict(session)

    def consume(self, token, csrf, authenticated):
        with self.lock:
            s = self.get(token)
            if (not s or s["auth"] != authenticated or not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf or "")
                    or not hmac.compare_digest(s["csrf"], csrf)):
                return None
            # Single-use form token prevents repetition when the browser resubmits a POST.
            self.items[token]["csrf"] = secrets.token_urlsafe(32)
            return dict(self.items[token])

    def login(self, token, password):
        with self.lock:
            self._prune()
            if len(self.failures) >= 5:
                return "blocked", None, None
            ok = False
            if len(password) <= 256:
                candidate = password_hash(password, bytes.fromhex(self.record["salt"]))
                ok = hmac.compare_digest(candidate, bytes.fromhex(self.record["hash"]))
            if not ok:
                self.failures.append(self.clock())
                return "wrong", None, None
            self.failures.clear()
            self.items.pop(token, None)
            return "ok", *self.new(True)

    def delete(self, token):
        with self.lock:
            self.items.pop(token, None)


def create_app(service, record, *, clock=time.monotonic):
    from fastapi import FastAPI, Request
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import HTMLResponse, RedirectResponse, Response

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    sessions = Sessions(record, clock)
    returns = AdminReturns(service)
    static = Path(__file__).with_name("admin_static")

    @app.middleware("http")
    async def private_headers(request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if host not in HOSTS or (request.method == "POST" and origin is not None and origin != "http://" + host):
            response = HTMLResponse("Niedozwolony host lub źródło żądania.", 403)
        else:
            response = await call_next(request)
        response.headers.update({
            "Cache-Control":"no-store", "Pragma":"no-cache", "X-Content-Type-Options":"nosniff",
            # "no-referrer" turns an ordinary browser form POST's Origin into "null".
            # Keep same-origin form submissions working without leaking referrers off-origin.
            "X-Frame-Options":"DENY", "Referrer-Policy":"same-origin",
            "Content-Security-Policy":"default-src 'none'; style-src 'self'; script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        })
        return response

    def cookie(response, token):
        # Plain HTTP is deliberately confined to the local machine (no LAN listener).
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
        return response

    def login_page(request, error="", code=200, fresh=False):
        token = request.cookies.get(COOKIE)
        session = sessions.get(token)
        if fresh or not session or session["auth"]:
            token, session = sessions.new()
        return cookie(HTMLResponse(views.login(session["csrf"], error), code), token)

    async def form(request):
        if request.headers.get("content-type","").split(";")[0] != "application/x-www-form-urlencoded":
            raise ValueError("Nieprawidłowy formularz.")
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > 16384:
                raise ValueError("Za duży formularz.")
        fields = parse_qs(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=16, errors="strict")
        if any(len(v) != 1 for v in fields.values()):
            raise ValueError("Powtórzone pola formularza.")
        return {k:v[0] for k,v in fields.items()}

    @app.get("/style.css")
    def style():
        return Response((static/"style.css").read_text(encoding="utf-8"), media_type="text/css")

    @app.get("/admin.js")
    def script():
        return Response((static/"admin.js").read_text(encoding="utf-8"), media_type="application/javascript")

    @app.get("/login")
    def login_get(request: Request):
        session = sessions.get(request.cookies.get(COOKIE))
        return RedirectResponse("/", 303) if session and session["auth"] else login_page(request)

    @app.post("/login")
    async def login_post(request: Request):
        try:
            values = await form(request)
        except (ValueError, UnicodeError):
            return login_page(request, "Nieprawidłowy formularz.", 400)
        token = request.cookies.get(COOKIE)
        if not sessions.consume(token, values.get("csrf"), False):
            return login_page(request, "Formularz wygasł. Spróbuj ponownie.", 403)
        result, new, _ = await run_in_threadpool(sessions.login, token, values.get("password",""))
        if result != "ok":
            message = "Zbyt wiele prób. Odczekaj 5 minut." if result == "blocked" else "Nieprawidłowe hasło."
            return login_page(request, message, 429 if result == "blocked" else 401)
        return cookie(RedirectResponse("/", 303), new)

    def render(request, page, session, **extra):
        return HTMLResponse(views.render(service, page, session["csrf"], request.query_params, **extra))

    @app.get("/")
    @app.get("/licenses")
    @app.get("/printers")
    @app.get("/diagnostics")
    @app.get("/operations")
    @app.get("/complaints")
    @app.get("/reservations")
    @app.get("/license/{license_id}")
    def dashboard(request: Request, license_id: str = ""):
        session = sessions.get(request.cookies.get(COOKIE))
        if not session or not session["auth"]:
            return RedirectResponse("/login", 303)
        return render(request, request.url.path.split("/")[1] or "overview", session, license_id=license_id)

    @app.post("/action")
    async def action(request: Request):
        token = request.cookies.get(COOKIE)
        current = sessions.get(token)
        if not current or not current["auth"]:
            return RedirectResponse("/login", 303)
        try:
            values = await form(request)
        except (ValueError, UnicodeError):
            return HTMLResponse("Nieprawidłowy formularz.", 400)
        session = sessions.consume(token, values.get("csrf"), True)
        if not session:
            return HTMLResponse("Formularz wygasł lub został już użyty. Wróć do panelu i odśwież stronę.", 403)
        name = values.get("action")
        if name == "logout":
            sessions.delete(token)
            response = RedirectResponse("/login", 303)
            response.delete_cookie(COOKIE)
            return response
        page = ("reservations" if name == "resolve" else "complaints"
                if name in ("request_return", "complete_return") else "licenses")

        if name in ("printer_add","printer_pilot","printer_cancel","printer_enable","printer_disable"):
            page = "printers"

        def mutate():
            if name == "printer_add":
                model = service.catalog.add(values.get("model"),values.get("note",""))
                return "Dodano model: " + model
            if name == "printer_pilot" and values.get("confirm") == "yes":
                result = service.catalog.start_pilot(values.get("model"),values.get("serial"),values.get("firmware",""))
                return {**result,"pilot_model":values["model"]}
            if name == "printer_cancel" and values.get("confirm") == "yes":
                service.catalog.cancel_pilot(values.get("model"))
                return "Anulowano test fizyczny."
            if name in ("printer_enable","printer_disable") and values.get("confirm") == "yes":
                service.catalog.set_public(values.get("model"),name=="printer_enable")
                return "Dopuszczono model do sprzedaży." if name=="printer_enable" else "Wstrzymano obsługę modelu dla klientów."
            if name == "issue_diagnostic":
                return service.issue_key("diagnostic",0,values.get("label","").strip())
            if name == "issue":
                return service.issue_key(values.get("kind"), int(values.get("credits","")),
                                         values.get("label","").strip(), values.get("order_ref","").strip() or None)
            if name == "topup":
                service.topup(values.get("license_id"), int(values.get("credits","")))
                return "Doładowano licencję."
            if name == "revoke" and values.get("confirm") == "yes":
                service.revoke(values.get("license_id"))
                return "Licencja została dezaktywowana."
            if name == "request_return" and values.get("confirm") == "yes":
                returns.request(values.get("license_id"), values.get("reason",""))
                return "Dodano zgłoszenie zwrotu. Licencja została zablokowana."
            if name == "complete_return" and values.get("confirm") == "yes":
                returns.complete(values.get("license_id"), values.get("completion_note",""))
                return "Zwrot oznaczono jako zrealizowany."
            if name == "resolve" and values.get("confirm") == "yes":
                result = service.resolve(values.get("operation_id"), values.get("decision"), values.get("reason",""))
                return "Rozliczono rezerwację: " + views.billing_label(result["billing_state"])
            raise ServiceError("Nieprawidłowa akcja lub brak potwierdzenia.")

        try:
            result = await run_in_threadpool(mutate)
        except (ServiceError, ValueError, TypeError) as exc:
            message = str(exc) if isinstance(exc, ServiceError) else "Sprawdź wartości formularza."
            return await run_in_threadpool(lambda:render(request, page, session, error=message))
        return await run_in_threadpool(lambda:render(request, page, session,
                  issued=result if isinstance(result,dict) else None,
                  message=result if isinstance(result,str) else "Utworzono licencję."))

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prywatny panel administratora Printer License")
    sub = parser.add_subparsers(dest="action", required=True)
    password = sub.add_parser("set-password")
    password.add_argument("--auth-file", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--db", required=True)
    serve.add_argument("--auth-file", required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.action == "set-password":
            set_password(args.auth_file)
        else:
            import uvicorn
            db = Path(args.db)
            if not db.is_file() or not db.stat().st_size:
                raise ValueError("Brak istniejącej bazy licencji. Nie utworzono pustej bazy.")
            record = load_record(args.auth_file)
            from contextlib import closing
            with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
                if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                    raise ValueError(f"Panel wymaga istniejącej bazy w schemacie {SCHEMA_VERSION}.")
            app = create_app(LicenseService(db), record)
            uvicorn.run(app, host="127.0.0.1", port=PORT, proxy_headers=False,
                        access_log=False, limit_concurrency=16, timeout_keep_alive=5)
    except (OSError, ValueError, ServiceError, sqlite3.Error) as exc:
        parser.exit(1, f"BŁĄD: {exc}\n")


if __name__ == "__main__":
    main()
