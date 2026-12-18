# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded, untrusted diagnostic evidence. No reset commands or credentials."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from threading import Lock
from uuid import uuid4

from printer_core import __version__
from printer_core.status import HEADER
from .common import ApiError, canonical, exact_fields, hex_id, identity_dict, identity_from_dict

STAGES = ("discovery", "transport_open", "identify", "prepare", "plan", "eeprom_read",
          "status", "identity_recheck", "report", "result", "transport_close")
TRANSPORTS = ("auto", "usb", "snmp", "unknown")
MAX_SAMPLES = 68
MAX_BYTES = 8000
MAX_SAMPLE = 1024
KEY_PATTERN = re.compile(rb"PSC-[SLD]-[A-Za-z0-9_-]{43}")


def clean_response(kind, raw):
    """Retain printer payload, not network envelopes, and mask known job data."""
    data = bytearray(raw)
    if kind == "status":
        start = (1 if data.startswith(b"\0") else 0)
        if data[start:].startswith(HEADER):
            pos = start + len(HEADER) + 2
            while pos + 2 <= len(data):
                tag, size = data[pos:pos+2]
                pos += 2
                if tag == 0x19:
                    end = min(pos+size, len(data))
                    data[pos:end] = b"\0" * (end-pos)
                pos += size
    return KEY_PATTERN.sub(lambda m: b"*"*len(m[0]), bytes(data))


class Trace:
    def __init__(self, transport="unknown"):
        self.id = uuid4().hex
        self.transport = transport if transport in TRANSPORTS else "unknown"
        self.stage = "discovery"
        self.device = None
        self.operation_id = None
        self.samples = []
        self.size = 0
        self.lock = Lock()
        self.omitted = 0

    def identify(self, identity):
        try:
            candidate = identity_dict(identity_from_dict(identity_dict(identity)))
            if self.device is None and not KEY_PATTERN.search(canonical(candidate).encode()):
                self.device = candidate
        except Exception:
            pass

    def capture(self, kind, raw, address=None):
        if not isinstance(raw, (bytes, bytearray)):
            return
        with self.lock:
            if len(self.samples) >= MAX_SAMPLES or self.size >= MAX_BYTES:
                self.omitted = min(self.omitted+1, 1000000)
                return
            limit = min(MAX_SAMPLE, MAX_BYTES-self.size)
            # Bound work even for unexpected large replies.
            original = bytes(raw[:limit])
            data = clean_response(kind, original)
            self.samples.append({"kind":kind, "address":address, "hex":data.hex(),
                                 "length":min(len(raw), 1000000000),
                                 "redacted":data != original})
            self.size += len(data)

    def body(self, exc=None, *, unavailable=(), reason=None):
        code = ("no_device" if exc is None else
                "api_error" if isinstance(exc, ApiError) else
                "network_error" if type(exc).__name__ == "NetworkError" else
                "transport_error" if isinstance(exc, OSError) else "diagnostic_error")
        # Distinguish predictable rejection classes without retaining arbitrary
        # exception messages, paths, addresses or credentials.
        if isinstance(exc,ApiError):
            if str(exc)=="Status nie potwierdza numeru seryjnego drukarki.":
                code="serial_mismatch"
            elif str(exc)=="Nieprawidłowy status ST2.":
                code="invalid_st2"
            elif self.stage=="prepare" and exc.status==400:
                code="preset_rejected"
        return {"state":"diagnostic_failure", "report_id":self.id,
                "operation_id":self.operation_id, "device":self.device,
                "transport":self.transport, "stage":self.stage, "reason":reason or code,
                "http_status":exc.status if isinstance(exc, ApiError) else None,
                "client_version":__version__, "unavailable":list(unavailable),
                "responses":list(self.samples), "omitted":self.omitted}


def validate(body):
    exact_fields(body, ("state","report_id","operation_id","device","transport","stage","reason",
                        "http_status","client_version","unavailable","responses","omitted"))
    hex_id(body["report_id"])
    if body["operation_id"] is not None:
        hex_id(body["operation_id"])
    if body["device"] is not None:
        identity_from_dict(body["device"])
    def require(ok):
        if not ok:
            raise ApiError(400,"Nieprawidłowy raport niepowodzenia diagnostyki.")
    require(body["state"] == "diagnostic_failure" and body["transport"] in TRANSPORTS
            and body["stage"] in STAGES and body["reason"] in
            ("no_device","api_error","network_error","transport_error","diagnostic_error","profile_not_tested","reset_unavailable","printer_error","serial_mismatch","invalid_st2","preset_rejected"))
    status = body["http_status"]
    require(status is None or type(status) is int and 400 <= status <= 599)
    require(isinstance(body["client_version"],str) and
            re.fullmatch(r"[0-9.]{1,24}",body["client_version"]) is not None)
    unavailable = body["unavailable"]
    require(isinstance(unavailable,list) and len(unavailable)<=2 and
            all(x in ("USB","Wi-Fi") for x in unavailable))
    require(type(body["omitted"]) is int and 0 <= body["omitted"] <= 1000000)
    responses=body["responses"]
    require(isinstance(responses,list) and len(responses)<=MAX_SAMPLES)
    total=0
    for sample in responses:
        exact_fields(sample, ("kind","address","hex","length","redacted"))
        require(sample["kind"] in ("identity","status","eeprom"))
        address=sample["address"]
        require((type(address) is int and 0<=address<=65535) if sample["kind"]=="eeprom" else address is None)
        value=sample["hex"]
        require(isinstance(value,str) and len(value)<=2*MAX_SAMPLE and len(value)%2==0
                and re.fullmatch(r"[0-9a-f]*",value) is not None)
        require(type(sample["length"]) is int and len(value)//2<=sample["length"]<=1000000000
                and type(sample["redacted"]) is bool)
        raw=bytes.fromhex(value)
        cleaned=clean_response(sample["kind"],raw)
        sample["hex"]=cleaned.hex()
        sample["redacted"]=sample["redacted"] or cleaned!=raw
        total += len(raw)
    require(total<=MAX_BYTES)
    encoded=canonical(body)
    require(not KEY_PATTERN.search(encoded.encode()))
    return encoded


class Reporter:
    """Save before sending; replay only with the same code and server. No key stored."""
    def __init__(self, api, directory):
        self.api = api
        scope=hashlib.sha256((getattr(api,"base","") + "\n" + api.key).encode()).hexdigest()
        self.directory=Path(directory)/"diagnostic-outbox"/scope if directory is not None else None

    def _send(self, body):
        try:
            answer=self.api.request("POST","/v2/report",body)
            return answer.get("report_id")==body["report_id"] and answer.get("stored") is True
        except Exception:
            return False

    def flush(self):
        if self.directory is None:
            return
        try:
            files=sorted(self.directory.glob("*.json"))[:20]
            for path in files:
                if path.stat().st_size>32768:
                    continue
                try:
                    body=json.loads(path.read_text(encoding="utf-8"))
                    validate(body)
                except (ValueError, ApiError):
                    continue
                if self._send(body):
                    path.unlink(missing_ok=True)
                else:
                    break
        except OSError:
            pass

    def record(self, body):
        path = None
        if self.directory is not None:
            try:
                self.directory.mkdir(mode=0o700,parents=True,exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self.directory,delete=False,mode="w",encoding="utf-8") as f:
                    temp=Path(f.name)
                    f.write(canonical(body))
                    f.flush()
                    os.fsync(f.fileno())
                path=self.directory/(hex_id(body["report_id"])+".json")
                os.replace(temp,path)
            except OSError:
                path=None
        if self._send(body):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            return "sent"
        return "queued" if path is not None else "lost"


def delivery_note(result):
    return {"sent":" Raport diagnostyczny zapisano na serwerze.",
            "queued":" Raport zapisano lokalnie; ponowna próba wysłania po użyciu tego samego kodu.",
            "lost":" Nie udało się zapisać ani przesłać raportu diagnostycznego."}[result]
