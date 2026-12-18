# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local-only administration and LAN server launcher."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import socket
import sys

from printer_core.models import ServiceError
from .service import LicenseService


def validate_systemd_socket(expected_path="/run/printer-license.sock", fd=3):
    """Never allow LIVE through a plain TCP listener or an arbitrary inherited fd."""
    if sys.platform != "linux" or os.getenv("LISTEN_PID") != str(os.getpid()) or os.getenv("LISTEN_FDS") != "1":
        raise ServiceError("Wymagane dokładnie jedno gniazdo przekazane przez systemd.")
    try:
        # socket(fileno) discovers the actual family; duplicate to avoid closing fd 3.
        with socket.socket(fileno=os.dup(fd)) as listener:
            if (listener.family != socket.AF_UNIX or listener.type != socket.SOCK_STREAM
                    or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
                raise ServiceError("API musi otrzymać nasłuchujące prywatne gniazdo AF_UNIX.")
            address = listener.getsockname()
            if address != expected_path:
                raise ServiceError("Nieoczekiwana ścieżka gniazda systemd.")
            # This path is created by the root-owned .socket unit, mode 0660.
            info = os.stat(address)
            if info.st_mode & 0o007:
                raise ServiceError("Gniazdo jest dostępne dla nieuprawnionych użytkowników.")
    except OSError as exc:
        raise ServiceError("Nieprawidłowe gniazdo systemd.") from exc


def main(argv=None):
    p = ArgumentParser(description="Printer License — serwer i lokalna administracja")
    p.add_argument("--db", default=os.getenv("PRINTER_LICENSE_DB","license-state/licenses.sqlite3"))
    sub = p.add_subparsers(dest="action",required=True)
    sub.add_parser("init")
    issue = sub.add_parser("issue")
    issue.add_argument("--kind", choices=("sandbox","live","diagnostic"),required=True)
    issue.add_argument("--credits",type=int,required=True)
    issue.add_argument("--label",default="")
    issue.add_argument("--order-ref",help="Unikalny identyfikator zamówienia, np. allegro:12345")
    topup = sub.add_parser("topup")
    topup.add_argument("--license-id",required=True)
    topup.add_argument("--credits",type=int,required=True)
    revoke = sub.add_parser("revoke")
    revoke.add_argument("--license-id",required=True)
    sub.add_parser("keys")
    sub.add_parser("operations")
    resolve = sub.add_parser("resolve",help="Rozlicz lub zwolnij rezerwację po weryfikacji")
    resolve.add_argument("--operation-id",required=True)
    resolve.add_argument("--decision",choices=("release","settle"),required=True)
    resolve.add_argument("--reason",required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host",default="127.0.0.1")
    serve.add_argument("--port",type=int,default=8443)
    serve.add_argument("--certfile")
    serve.add_argument("--keyfile")
    serve.add_argument("--insecure-sandbox",action="store_true")
    serve.add_argument("--enable-live",action="store_true")
    serve.add_argument("--systemd-socket", action="store_true",
                       help="Tylko prywatne gniazdo AF_UNIX przekazane przez systemd (HTTPS w reverse proxy).")
    a = p.parse_args(argv)
    try:
        if a.action == "serve":
            tls = bool(a.certfile and a.keyfile)
            if a.systemd_socket:
                if a.certfile or a.keyfile or a.insecure_sandbox or a.host != "127.0.0.1" or a.port != 8443:
                    raise ServiceError("Gniazdo systemd nie może być łączone z portem TCP ani lokalnym TLS.")
                validate_systemd_socket()
                db_path = Path(a.db)
                if not db_path.is_file() or not db_path.stat().st_size:
                    raise ServiceError("Brak istniejącej bazy produkcyjnej. Nie utworzono pustej bazy.")
            elif bool(a.certfile) != bool(a.keyfile) or tls == a.insecure_sandbox:
                raise ServiceError("Podaj parę --certfile/--keyfile albo jawne --insecure-sandbox.")
            if a.enable_live and not (tls or a.systemd_socket):
                raise ServiceError("Tryb live wymaga HTTPS.")
            if not 1 <= a.port <= 65535:
                raise ServiceError("Nieprawidłowy port.")
        # Restrict new local database and journal files on POSIX.
        if os.name == "posix":
            os.umask(0o077)
        svc = LicenseService(a.db, allow_live=(a.action == "serve" and a.enable_live),
                             hourly_prepare_limit=120 if a.action == "serve" and a.systemd_socket else None)
        if a.action == "serve":
            try:
                import uvicorn
                from .api import create_app
            except ImportError as exc:
                raise ServiceError("Zainstaluj dodatek: python -m pip install .[server]") from exc
            uvicorn.run(create_app(svc, sandbox_only=a.insecure_sandbox),
                        host=a.host, port=a.port, fd=3 if a.systemd_socket else None,
                        ssl_certfile=a.certfile, ssl_keyfile=a.keyfile,
                        access_log=False, proxy_headers=False, limit_concurrency=64,
                        timeout_keep_alive=5, timeout_graceful_shutdown=30,
                        server_header=False)
            return 0
        if a.action=="init":
            result={"initialized":True}
        elif a.action=="issue":
            result=svc.issue_key(a.kind,a.credits,a.label,a.order_ref)
        elif a.action=="topup":
            result=svc.topup(a.license_id,a.credits)
        elif a.action=="revoke":
            svc.revoke(a.license_id)
            result={"revoked":True}
        elif a.action=="keys":
            result=svc.list_keys()
        elif a.action=="resolve":
            result=svc.resolve(a.operation_id,a.decision,a.reason)
        else:
            result=svc.list_operations()
        print(json.dumps(result,indent=2,ensure_ascii=False))
        return 0
    except (ServiceError,ValueError,OSError) as exc:
        print("BŁĄD:",str(exc),file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
