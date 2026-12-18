# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal HTTPS download gate; all verification is server-side."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from html import escape
import json
import os
from pathlib import Path
import re
from threading import BoundedSemaphore
from urllib.parse import parse_qs, urlencode
from urllib.request import build_opener, HTTPSHandler, ProxyHandler, HTTPRedirectHandler, Request

from fastapi import FastAPI, Request as Incoming
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.concurrency import run_in_threadpool
from .release import load_release, REPO

HOST = "papersreset.pl"
ACTION = "download"
VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
ASSETS = Path(__file__).with_name("assets")
MAX_FORM = 4096


@dataclass(frozen=True)
class Config:
    site_key: str
    secret: str
    release_dir: Path

    def __post_init__(self):
        if not isinstance(self.site_key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,128}",self.site_key):
            raise ValueError("Invalid Turnstile site key")
        if not isinstance(self.secret,str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,256}",self.secret):
            raise ValueError("Invalid Turnstile secret")

    @classmethod
    def from_env(cls):
        secret_file=Path(os.environ["CREDENTIALS_DIRECTORY"]) / "turnstile"
        return cls(os.environ["PAPERRESET_SITE_KEY"],secret_file.read_text(encoding="utf-8").strip(),
                   Path(os.environ.get("PAPERRESET_RELEASE_DIR","/var/lib/paperreset-download/current")))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Verify:
    def __init__(self, secret):
        self.secret=secret
        self.opener=build_opener(ProxyHandler({}),HTTPSHandler(),NoRedirect())
        self.slots=BoundedSemaphore(8)

    def __call__(self, token):
        if not self.slots.acquire(blocking=False):
            return False
        try:
            # Cloudflare provides single-use token validation. No client IP,
            # cookies, license or serial are forwarded; the request is TLS.
            req=Request(VERIFY_URL,data=urlencode({"secret":self.secret,"response":token}).encode(),
                        headers={"Content-Type":"application/x-www-form-urlencoded","Accept":"application/json"})
            with self.opener.open(req,timeout=8) as response:
                raw=response.read(16385)
            if len(raw)>16384:
                return False
            result=json.loads(raw)
            return (isinstance(result,dict) and result.get("success") is True
                    and result.get("hostname")==HOST and result.get("action")==ACTION)
        except Exception:
            # Failed provider/network/parse response never authorizes a file.
            return False
        finally:
            self.slots.release()


def page(config, release, message=""):
    note=f'<p class="feedback" role="alert">{escape(message)}</p>' if message else ""
    if release:
        metadata=(f'<div class="file-info"><div><strong>Windows 10 / 11</strong><span>64-bit (x64)</span></div>'
                  f'<div><strong>v{escape(release.version)}</strong><span>{release.size/1024/1024:.1f} MB · plik EXE</span></div></div>')
        downloads=f'''{metadata}
          <div class="test-notice"><strong>Wersja testowa bez podpisu cyfrowego</strong>
          <p>Windows może wyświetlić ostrzeżenie lub zablokować plik. Nie wyłączaj zabezpieczeń systemu.</p></div>
          <form method="post" action="/download" id="download-form">
            <div class="cf-turnstile" data-sitekey="{escape(config.site_key,quote=True)}" data-action="{ACTION}"
              data-callback="captchaReady" data-expired-callback="captchaExpired" data-error-callback="captchaError" data-size="flexible"></div>
            <button type="submit" id="download-button" disabled>Pobierz instalator</button>
            <p class="form-status" id="form-status" aria-live="polite">Potwierdź, że nie jesteś robotem.</p>
            <noscript>Włącz JavaScript, aby potwierdzić CAPTCHA.</noscript>
          </form>
          <details class="checksum"><summary>Sprawdź sumę SHA-256</summary><code>{escape(release.sha256)}</code></details>'''
        source=f'<a href="{escape(release.source_url,quote=True)}">Kod źródłowy (AGPL-3.0)</a>'
        scripts='<script src="/assets/site.js" defer></script><script src="https://challenges.cloudflare.com/turnstile/v0/api.js" defer></script>'
    else:
        downloads='<div class="unavailable">Instalator nie jest jeszcze dostępny.</div>'
        source=f'<a href="{REPO}">Kod źródłowy (AGPL-3.0)</a>'
        scripts=""
    return f'''<!doctype html>
<html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>PaperReset — Pobierz program</title><link rel="stylesheet" href="/assets/style.css">{scripts}</head>
<body><main>
<header class="brand"><div class="brand-name"><span class="mark" aria-hidden="true">P</span>PaperReset</div><span class="brand-domain">papersreset.pl</span></header>
<section class="intro"><h1>Pobierz Printer Pampers Reset</h1><p>Program do serwisowania liczników absorbera zużytego tuszu w obsługiwanych drukarkach Epson.</p></section>
<section class="card" aria-label="Pobieranie programu">{note}{downloads}</section>
<div class="instructions"><p><strong>Masz klucz produktu?</strong> Po pobraniu zainstaluj program, podłącz drukarkę i wklej otrzymany kod.</p>
<p>Reset licznika wykonuj dopiero po fizycznej wymianie lub serwisie absorbera.</p></div>
<footer><span>Pomoc: <a href="mailto:printerpampersreset@gmail.com">printerpampersreset@gmail.com</a></span>{source}</footer>
</main></body></html>'''


def create_app(config=None, *, verifier=None):
    @asynccontextmanager
    async def lifespan(app):
        cfg=config or Config.from_env()
        app.state.config=cfg
        app.state.verify=verifier or Verify(cfg.secret)
        try:
            app.state.release=load_release(cfg.release_dir)
        except (OSError,ValueError):
            # A broken/missing release is never offered. Do not expose paths.
            app.state.release=None
        yield

    app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

    @app.middleware("http")
    async def headers(request, call_next):
        if request.headers.get("host")!=HOST:
            response=Response("Niedozwolony host.",status_code=421)
        else:
            response=await call_next(request)
        response.headers.update({
            "Cache-Control":"no-store, private", "Pragma":"no-cache", "X-Content-Type-Options":"nosniff",
            "X-Frame-Options":"DENY","Referrer-Policy":"same-origin",
            "Content-Security-Policy":"default-src 'none'; script-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; style-src 'self'; connect-src 'self' https://challenges.cloudflare.com; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            "Permissions-Policy":"camera=(), microphone=(), geolocation=()",
            "Strict-Transport-Security":"max-age=31536000",
        })
        return response

    def render(message="", status=200):
        return HTMLResponse(page(app.state.config,app.state.release,message),status_code=status)

    @app.get("/")
    def index():
        return render()

    @app.get("/assets/style.css")
    def stylesheet():
        return Response((ASSETS/"style.css").read_bytes(),media_type="text/css")

    @app.get("/assets/site.js")
    def script():
        return Response((ASSETS/"site.js").read_bytes(),media_type="text/javascript")

    @app.post("/download")
    async def download(request: Incoming):
        if request.headers.get("origin")!="https://"+HOST:
            return render("Odśwież stronę i spróbuj ponownie.",403)
        if app.state.release is None:
            return render("Instalator nie jest jeszcze dostępny.",503)
        if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
            return render("Nieprawidłowy formularz.",400)
        if request.headers.get("range") is not None:
            return render("Pobierz plik ponownie po weryfikacji.",400)
        raw=bytearray()
        try:
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw)>MAX_FORM:
                    return render("Żądanie jest zbyt duże.",413)
            form=parse_qs(raw.decode("utf-8"),strict_parsing=True,max_num_fields=2,errors="strict")
            tokens=form.get("cf-turnstile-response",[])
            if set(form)!={"cf-turnstile-response"} or len(tokens)!=1 or not 1<=len(tokens[0])<=2048:
                return render("Potwierdź CAPTCHA i spróbuj ponownie.",400)
        except (ValueError,UnicodeError):
            return render("Nieprawidłowy formularz.",400)
        if await run_in_threadpool(app.state.verify,tokens[0]) is not True:
            return render("Weryfikacja nie powiodła się lub wygasła. Spróbuj ponownie.",403)
        rel=app.state.release
        if not rel.path.is_file() or rel.path.stat().st_size!=rel.size:
            return render("Plik jest chwilowo niedostępny.",503)
        # Only this POST can serve the installer. No static URL, no query token.
        return FileResponse(rel.path,media_type="application/octet-stream",filename=rel.file,
                            headers={"Accept-Ranges":"none"})

    return app
