# SPDX-License-Identifier: AGPL-3.0-or-later
"""Licensed client: transport stays local, factory write frames come from the API."""
from argparse import ArgumentParser
from dataclasses import asdict
import getpass
import ipaddress
import json
import os
import re
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request,
                            build_opener)
from uuid import uuid4

from printer_core import __version__
from printer_core.engine import now
from printer_core.journal import JsonlJournal
from printer_core.models import ServiceError
from printer_core.profiles import normalize
from printer_core.protocol import command, parse_read, parse_write
from printer_core.snmp import SnmpTransport
from printer_core.transports import Simulator, UsbD4Transport

from .diagnostic_trace import Trace, Reporter, delivery_note, clean_response
from .common import (API_VERSION, MAX_BODY, MAX_STEPS, ApiError, SandboxProfiles,
                     exact_fields, hex_id, identity_dict, identity_from_dict, verify_frame)


class NetworkError(ServiceError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HttpApi:
    def __init__(self, base_url, key, *, ca_file=None, insecure_sandbox=False, timeout=15):
        url = urlsplit(base_url)
        if (url.scheme not in ("https", "http") or not url.hostname or url.username
                or url.password or url.path not in ("", "/") or url.query or url.fragment):
            raise ServiceError("Podaj sam adres serwera HTTP(S), bez danych logowania i ścieżki.")
        if not isinstance(key, str) or not re.fullmatch(r"PSC-[SLD]-[A-Za-z0-9_-]{43}", key):
            raise ServiceError("Nieprawidłowy format klucza.")
        if url.scheme == "http":
            try:
                ip = ipaddress.ip_address(url.hostname)
                local = ip.is_loopback or (ip.version == 4 and any(ip in net for net in
                        map(ipaddress.ip_network, ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))))
            except ValueError:
                local = url.hostname == "localhost"
            if not insecure_sandbox or not local or not key.startswith("PSC-S-"):
                raise ServiceError("HTTP dozwolone tylko dla testowego klucza sandbox i jawnej lokalnej zgody.")
        ctx = ssl.create_default_context(cafile=ca_file)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        # Direct LAN connection; do not forward bearer tokens to redirects or proxies.
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=ctx))
        self.base = base_url.rstrip("/")
        self.key = key
        self.timeout = timeout
        self.secure = url.scheme == "https"

    @staticmethod
    def _json(response):
        raw = response.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ServiceError("Odpowiedź serwera zbyt duża.")
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ServiceError("Nieprawidłowa odpowiedź JSON.") from exc
        if not isinstance(data, dict):
            raise ServiceError("Nieprawidłowa odpowiedź serwera.")
        return data

    def request(self, method, path, body=None):
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {"Authorization": "Bearer " + self.key, "Accept": "application/json",
                   "User-Agent": f"PrinterPampersReset/{__version__} (Desktop; API/{API_VERSION})"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return self._json(response)
        except HTTPError as exc:
            try:
                detail = self._json(exc).get("error", "Żądanie odrzucone.")
            except ServiceError:
                detail = "Żądanie odrzucone."
            raise ApiError(exc.code, str(detail)[:300]) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise NetworkError("Nie udało się połączyć z serwerem licencji lub zweryfikować TLS.") from exc


class LicensedClient:
    def __init__(self, api, transport, journal, *, clock=time.time):
        self.api, self.transport, self.journal, self.clock = api, transport, journal, clock

    def _request(self, method, path, body=None, *, retry_network=False):
        try:
            return self.api.request(method,path,body)
        except NetworkError:
            if not retry_network:
                raise
            # Only retry the same idempotent API request, never a printer write.
            return self.api.request(method,path,body)

    @staticmethod
    def _int(value, minimum, maximum):
        if type(value) is not int or not minimum <= value <= maximum:
            raise ServiceError("Nieprawidłowa liczba w planie serwera.")
        return value

    def _identity(self, expected_model):
        ident = self.transport.identify()
        if normalize(ident.model) != normalize(expected_model):
            raise ServiceError("Model drukarki nie odpowiada wybranemu.")
        identity_from_dict(identity_dict(ident))
        return ident

    def _read(self, frame, address, width):
        return parse_read(self.transport.exchange(frame), address, width)

    def _prepared(self, response, ident, mode, rid, *, allowed_states=("prepared","issued","no_change")):
        exact_fields(response, ("api_version","operation_id","request_id","mode","state","device",
                               "profile","expires_at","credits_remaining","read_width","write_width","steps"))
        opid = hex_id(response["operation_id"])
        if (response["api_version"] != API_VERSION or response["request_id"] != rid
                or response["mode"] != mode or identity_from_dict(response["device"]) != ident
                or response["state"] not in allowed_states
                or not isinstance(response["profile"], str)
                or not re.fullmatch(r"[a-f0-9]{64}",response["profile"])):
            raise ServiceError("Plan serwera dotyczy innej operacji lub urządzenia.")
        expiry = self._int(response["expires_at"],0,2**63-1)
        if self.clock() >= expiry:
            raise ServiceError("Plan odczytu wygasł.")
        self._int(response["credits_remaining"],0,1000000)
        rwidth = self._int(response["read_width"],1,2)
        wwidth = self._int(response["write_width"],1,2)
        if not isinstance(response["steps"],list) or not 1 <= len(response["steps"]) <= MAX_STEPS:
            raise ServiceError("Nieprawidłowa długość mapy.")
        steps, seen = [], set()
        for step in response["steps"]:
            exact_fields(step, ("address","target","read_frame"))
            addr = self._int(step["address"],0,2**(8*min(rwidth,wwidth))-1)
            target = self._int(step["target"],0,255)
            if addr in seen:
                raise ServiceError("Powtarzający się adres w planie.")
            seen.add(addr)
            frame = verify_frame(step["read_frame"],addr,rwidth,65)
            steps.append((addr,target,frame))
        return opid, rwidth, wwidth, steps

    def _authorized(self, response, prep, ident, observed, steps, wwidth):
        exact_fields(response, ("api_version","operation_id","mode","device","profile",
                                "state","expires_at","debited","reserved","billing_state","credits_remaining","steps"))
        if (response["api_version"] != API_VERSION or response["operation_id"] != prep["operation_id"]
                or response["mode"] != prep["mode"] or response["profile"] != prep["profile"]
                or identity_from_dict(response["device"]) != ident):
            raise ServiceError("Autoryzacja nie odpowiada planowi.")
        count = sum(item["value"] != target for item,(_,target,_) in zip(observed,steps))
        state = "issued" if count else "no_change"
        if (response["state"] != state or self._int(response["debited"],0,1)!=0
                or self._int(response["reserved"],0,1)!=bool(count)
                or response["billing_state"] != ("held" if count else "none")):
            raise ServiceError("Nieprawidłowy stan rezerwacji.")
        expiry = self._int(response["expires_at"],0,2**63-1)
        if self.clock() >= expiry:
            raise ServiceError("Zezwolenie na zapis wygasło.")
        self._int(response["credits_remaining"],0,1000000)
        if not isinstance(response["steps"],list) or len(response["steps"]) != len(steps):
            raise ServiceError("Niepełna autoryzacja.")
        writes = []
        for got,(addr,target,read),old in zip(response["steps"],steps,observed):
            exact_fields(got, ("address","before","after","write_frame"))
            if (self._int(got["address"],0,65535) != addr
                    or self._int(got["before"],0,255) != old["value"]
                    or self._int(got["after"],0,255) != target):
                raise ServiceError("Serwer zmienił wartości zatwierdzonego planu.")
            if old["value"] == target:
                if got["write_frame"] is not None:
                    raise ServiceError("Nieoczekiwany zapis niezmienionej komórki.")
                continue
            frame = verify_frame(got["write_frame"],addr,wwidth,66,value=target,read_key=read[4:6])
            writes.append((addr,target,read,frame))
        return expiry,writes

    def _report(self, opid, state, verified, observed):
        try:
            ret = self._request("POST","/v2/report",
                                {"operation_id":opid,"state":state,"verified_changes":verified,
                                 "observed":observed},
                                retry_network=True)
            if (ret.get("operation_id") == opid and ret.get("state") == state
                    and ret.get("reported") is True
                    and ret.get("billing_state") in ("held","settled","released")):
                return ret
        except Exception:
            pass
        return None

    def diagnose(self, expected_model, *, expected_serial=None, request_id=None, transport_name=None, trace=None,
                 defer_success_report=False):
        """Read only, capturing bounded printer evidence before parsing or API validation."""
        if self.transport.simulated or not self.api.secure or not self.api.key.startswith("PSC-D-"):
            raise ServiceError("Diagnostyka fizyczna wymaga HTTPS i klucza PSC-D.")
        trace=trace or Trace(transport_name or ("snmp" if isinstance(self.transport,SnmpTransport) else
                                      "usb" if isinstance(self.transport,UsbD4Transport) else "unknown"))
        reporter=Reporter(self.api,getattr(self.journal,"directory",None))
        reporter.flush()
        ident=None

        def identify():
            try:
                found=self.transport.identify()
                trace.identify(found)
                if normalize(found.model)!=normalize(expected_model):
                    raise ServiceError("Model drukarki nie odpowiada wybranemu.")
                identity_from_dict(identity_dict(found))
                return found
            finally:
                trace.capture("identity",getattr(self.transport,"last_identity_response",None))

        try:
            trace.stage="identify"
            ident=identify()
            if expected_serial is not None and ident.serial != expected_serial:
                raise ServiceError("Dane drukarki zmieniły się. Wyszukaj ją ponownie.")
            rid=hex_id(request_id or uuid4().hex)
            trace.stage="prepare"
            prep=self._request("POST","/v2/prepare",
                               {"request_id":rid,"mode":"diagnostic","device":identity_dict(ident)},retry_network=True)
            trace.stage="plan"
            opid,rwidth,_,steps=self._prepared(prep,ident,"diagnostic",rid,allowed_states=("prepared","no_change"))
            trace.operation_id=opid
            trace.stage="eeprom_read"
            observed=[]
            for a,_,frame in steps:
                raw=self.transport.exchange(frame)
                trace.capture("eeprom",raw,a)
                observed.append({"address":a,"value":parse_read(raw,a,rwidth)})
            trace.stage="status"
            status=self.transport.exchange(command(b"st",b"\x01"))
            trace.capture("status",status)
            trace.stage="identity_recheck"
            if identify()!=ident:
                raise ServiceError("Drukarka zmieniła się podczas diagnostyki.")
            trace.stage="report"
            result=self._request("POST","/v2/report",{"operation_id":opid,"state":"diagnostic_read",
                    "device":identity_dict(ident),"observed":observed,"st2_hex":clean_response("status",status).hex()},retry_network=True)
            trace.stage="result"
            exact_fields(result,("operation_id","state","reported","profile_tested","reset_available",
                                 "changed_count","printer_state","error_code","credits_remaining","debited","reserved","billing_state"))
            if (result["operation_id"]!=opid or result["state"]!="diagnostic_read" or result["reported"] is not True
                    or type(result["profile_tested"]) is not bool or type(result["reset_available"]) is not bool
                    or (result["reset_available"] and not result["profile_tested"])
                    or self._int(result["changed_count"],0,len(steps)) != sum(v["value"]!=target for v,(_,target,_) in zip(observed,steps))
                    or any(self._int(result[k],0,0)!=0 for k in ("credits_remaining","debited","reserved"))
                    or result["billing_state"]!="none" or not isinstance(result["printer_state"],str)
                    or (result["error_code"] is not None and not re.fullmatch(r"[A-F0-9]{2}",str(result["error_code"])))):
                raise ServiceError("Nieprawidłowy wynik diagnostyki.")
            reason=None
            if not result["reset_available"] or result["printer_state"]=="error" or result["error_code"]:
                reason=("profile_not_tested" if not result["profile_tested"] else
                        "reset_unavailable" if not result["reset_available"] else "printer_error")
            elif trace.usbprint_events:
                reason="usbprint_read"
            if reason:
                if defer_success_report:
                    result["_diagnostic_reason"]=reason
                else:
                    result["diagnostic_delivery"]=reporter.record(trace.body(reason=reason))
            return result
        except Exception as exc:
            # A missing preset is not a reason to probe arbitrary EEPROM cells.
            # Request only standard read-only ST2 once from an identified Epson.
            if ident is not None and trace.stage in ("prepare","plan","eeprom_read"):
                try:
                    trace.capture("status",self.transport.exchange(command(b"st",b"\x01")))
                except Exception:
                    pass
            delivery=reporter.record(trace.body(exc))
            raise ServiceError(str(exc)+delivery_note(delivery)) from exc

    def confirm(self, expected_model, opid, *, restart_confirmed):
        """Read-only confirmation after manual restart; never writes EEPROM."""
        if getattr(self.transport,"read_only",False):
            raise ServiceError("Ten transport jest dostępny wyłącznie w diagnostyce.")
        if self.transport.simulated or not self.api.secure or getattr(self.api,"key","").startswith("PSC-D-"):
            raise ServiceError("Potwierdzenie restartu dotyczy fizycznej drukarki przez HTTPS.")
        if not restart_confirmed:
            raise ServiceError("Uruchom ponownie drukarkę i jawnie potwierdź restart.")
        ident=self._identity(expected_model)
        opid=hex_id(opid)
        body={"operation_id":opid}
        prep=dict(self._request("POST","/v2/verification_plan",body,retry_network=True))
        verification_id=hex_id(prep.pop("verification_id",None))
        if prep["operation_id"]!=opid:
            raise ServiceError("Inna operacja.")
        _,rwidth,_,steps=self._prepared(prep,ident,"live",prep["request_id"],
                                       allowed_states=("issued","memory_verified","interrupted","not_attempted"))
        observed=[{"address":a,"value":self._read(frame,a,rwidth)} for a,_,frame in steps]
        status=self.transport.exchange(command(b"st",b"\x01"))
        if self._identity(expected_model)!=ident:
            raise ServiceError("Drukarka zmieniła się podczas potwierdzenia.")
        result=self._request("POST","/v2/finalize",{"operation_id":opid,"verification_id":verification_id,
                   "device":identity_dict(ident),"observed":observed,"st2_hex":status.hex(),
                   "restart_confirmed":True},retry_network=True)
        if result.get("operation_id")!=opid or type(result.get("post_restart_verified")) is not bool:
            raise ServiceError("Nieprawidłowy wynik rozliczenia.")
        # Local journal from original operation may not exist on a different PC.
        try:
            self.journal.append(opid,{"event":"post_restart_confirmation","time":now(),
                                     "post_restart_verified":result["post_restart_verified"],
                                     "billing_state":result.get("billing_state")})
        except OSError:
            pass
        return result

    def reset(self, expected_model, *, apply=False, absorber_serviced=False, confirm_serial="",
              request_id=None, expected_serial=None, on_plan=lambda plan: None):
        if getattr(self.transport,"read_only",False):
            raise ServiceError("Ten transport jest dostępny wyłącznie w diagnostyce.")
        if getattr(self.api,"key","").startswith("PSC-D-"):
            raise ServiceError("Kod diagnostyczny nie zezwala na reset. Użyj diagnostyki.")
        ident = self._identity(expected_model)
        if expected_serial is not None and ident.serial != expected_serial:
            raise ServiceError("Dane drukarki zmieniły się. Wyszukaj ją ponownie.")
        mode = "sandbox" if self.transport.simulated else "live"
        if mode == "live" and not self.api.secure:
            raise ServiceError("Fizyczne operacje wymagają HTTPS.")
        rid = hex_id(request_id or uuid4().hex)
        prep = self._request("POST","/v2/prepare",
                             {"request_id":rid,"mode":mode,"device":identity_dict(ident)}, retry_network=True)
        opid, rwidth, wwidth, steps = self._prepared(prep,ident,mode,rid)
        observed = [{"address":a,"value":self._read(frame,a,rwidth)} for a,_,frame in steps]
        public_plan = {"operation_id":opid,"request_id":rid,"mode":mode,"device":identity_dict(ident),
                       "credits_remaining":prep["credits_remaining"],
                       "changes":[{"address":a,"before":old["value"],"after":v}
                                  for (a,v,_),old in zip(steps,observed)]}
        on_plan(public_plan)
        if not apply:
            return {"operation_id":opid,"state":"preview","debited":0}
        if confirm_serial != ident.serial or (mode == "live" and not absorber_serviced):
            raise ServiceError("Potwierdź numer seryjny i fizyczną obsługę absorbera.")
        if prep["state"] != "prepared":
            # Never resume a previously issued plan through the CLI. In-process
            # retries below are safe because no printer writes have started.
            raise ServiceError("Operacja była już autoryzowana. Sprawdź dziennik i skontaktuj się z administratorem.")
        if self._identity(expected_model) != ident or any(
                self._read(frame,a,rwidth) != old["value"]
                for (a,_,frame),old in zip(steps,observed)):
            raise ServiceError("Stan drukarki zmienił się przed autoryzacją.")
        # Persist local evidence before authorization/credit debit.
        self.journal.create(opid, {"event":"prepared","time":now(), "kind":"licensed_reset", **public_plan})
        self.journal.append(opid, {"event":"authorization_requested","time":now()})
        try:
            auth = self._request("POST","/v2/authorize",{"operation_id":opid,"observed":observed,
                                "confirm_serial":confirm_serial,"absorber_serviced":absorber_serviced},
                                retry_network=True)
            expiry,writes = self._authorized(auth,prep,ident,observed,steps,wwidth)
        except Exception as exc:
            self.journal.append(opid, {"event":"authorization_unconfirmed","time":now()})
            raise ServiceError(f"Nie wydano zapisu; sprawdź stan operacji {opid} na serwerze przed ponowieniem. {exc}") from exc
        if not writes:
            self.journal.append(opid, {"event":"no_change","time":now()})
            return {"operation_id":opid,"state":"no_change","debited":0,"reserved":0,"billing_state":"none",
                    "credits_remaining":auth["credits_remaining"]}
        verified = 0
        final_observed = None
        attempted = False
        state = "not_attempted"
        error = None
        try:
            self.journal.append(opid, {"event":"authorized","time":now(),"expires_at":expiry})
            if self.clock() >= expiry or self._identity(expected_model) != ident or any(
                    self._read(frame,a,rwidth) != old["value"]
                    for (a,_,frame),old in zip(steps,observed)):
                raise ServiceError("Plan przestał odpowiadać drukarce po autoryzacji.")
            for addr,target,read,write in writes:
                if self.clock() >= expiry:
                    raise ServiceError("Zezwolenie wygasło; przerwano zapis.")
                self.journal.append(opid, {"event":"write_intent","time":now(),"address":addr})
                attempted = True
                parse_write(self.transport.exchange(write))
                if self._read(read,addr,rwidth) != target:
                    raise ServiceError("Odczyt zwrotny nie potwierdził zapisu.")
                verified += 1
                self.journal.append(opid, {"event":"verified","time":now(),"address":addr})
            values = [{"address":a,"value":self._read(frame,a,rwidth)} for a,_,frame in steps]
            if any(item["value"]!=target for item,(_,target,_) in zip(values,steps)):
                raise ServiceError("Końcowa weryfikacja pamięci nie powiodła się.")
            self.journal.append(opid, {"event":"memory_verified","time":now()})
            final_observed=values
            state = "memory_verified"
        except Exception as exc:
            state = "interrupted" if attempted else "not_attempted"
            error = type(exc).__name__
            try:
                self.journal.append(opid, {"event":state,"time":now(),"error":error})
            except OSError:
                pass
        report = self._report(opid,state,verified,final_observed if state=="memory_verified" else None)
        reported = report is not None
        try:
            self.journal.append(opid, {"event":"report","time":now(),"reported":reported,
                                      "billing_state":report.get("billing_state") if reported else "unknown"})
        except OSError:
            pass
        return {"operation_id":opid,"state":state,
                "debited":report.get("debited") if reported else None,
                "reserved":report.get("reserved") if reported else None,
                "billing_state":report.get("billing_state") if reported else "unknown",
                "credits_remaining":report.get("credits_remaining") if reported else None,
                "verified_changes":verified,"target_cells":len(steps),
                "restart_required":state=="memory_verified" and mode=="live",
                "reported":reported,"error":error}


def main(argv=None):
    p = ArgumentParser(description="Printer service — klient licencjonowany")
    p.add_argument("action", choices=("balance","reset","confirm","operation","diagnose"))
    p.add_argument("--server", required=True)
    p.add_argument("--ca-file")
    p.add_argument("--insecure-sandbox", action="store_true")
    p.add_argument("--transport", choices=("sim","snmp","usb"), default="sim")
    p.add_argument("--model", default="L3160")
    p.add_argument("--ip")
    p.add_argument("--usb-index", type=int)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--absorber-serviced", action="store_true")
    p.add_argument("--confirm-serial", default="")
    p.add_argument("--request-id")
    p.add_argument("--operation-id")
    p.add_argument("--restart-confirmed",action="store_true")
    p.add_argument("--journal-dir", default="journals")
    a = p.parse_args(argv)
    transport = None
    opening_trace = None
    reporter = None
    try:
        key = os.getenv("PRINTER_LICENSE_KEY") or getpass.getpass("Klucz licencyjny: ")
        api = HttpApi(a.server,key,ca_file=a.ca_file,insecure_sandbox=a.insecure_sandbox)
        if a.action == "balance":
            print(json.dumps(api.request("GET","/v2/balance"),indent=2,ensure_ascii=False))
            return 0
        if a.action=="operation":
            if not a.operation_id:
                p.error("operation wymaga --operation-id.")
            print(json.dumps(api.request("POST","/v2/operation",{"operation_id":hex_id(a.operation_id)}),
                             indent=2,ensure_ascii=False))
            return 0
        if a.action=="confirm" and (not a.operation_id or not a.restart_confirmed or a.transport=="sim"):
            p.error("confirm wymaga fizycznego transportu, --operation-id i --restart-confirmed.")
        if a.action == "diagnose" and (a.transport == "sim" or a.apply or not key.startswith("PSC-D-")):
            raise ServiceError("Diagnostyka wymaga fizycznego transportu, kodu PSC-D i nie przyjmuje --apply.")
        if key.startswith("PSC-D-") and a.action != "diagnose":
            raise ServiceError("Kod diagnostyczny nie zezwala na reset. Użyj diagnose.")
        if a.action=="diagnose":
            if api.request("GET","/v2/balance").get("kind")!="diagnostic":
                raise ServiceError("Wymagany kod diagnostyczny.")
            reporter=Reporter(api,a.journal_dir)
            reporter.flush()
            opening_trace=Trace(a.transport)
            opening_trace.stage="transport_open"
        if a.transport == "sim":
            if not key.startswith("PSC-S-"):
                raise ServiceError("Symulator wymaga klucza sandbox.")
            transport = Simulator(a.model,SandboxProfiles(),lab_mode=True)
        else:
            if not api.secure or not key.startswith(("PSC-L-","PSC-D-")):
                raise ServiceError("Fizyczne urządzenie wymaga HTTPS i klucza live.")
            if a.apply and not (a.absorber_serviced and a.confirm_serial):
                raise ServiceError("Przed zapisem potwierdź obsługę absorbera i numer seryjny.")
            if a.transport == "snmp":
                if not a.ip:
                    p.error("SNMP wymaga --ip.")
                transport = SnmpTransport(a.ip,os.getenv("PRINTER_SNMP_COMMUNITY","public"))
            else:
                transport = UsbD4Transport(a.usb_index)
        client = LicensedClient(api,transport,JsonlJournal(a.journal_dir))
        if a.action=="diagnose":
            opening_trace=None
            result=client.diagnose(a.model,request_id=a.request_id,transport_name=a.transport)
            print(json.dumps(result,indent=2,ensure_ascii=False))
            return 0
        if a.action=="confirm":
            result=client.confirm(a.model,a.operation_id,restart_confirmed=a.restart_confirmed)
            print(json.dumps(result,indent=2,ensure_ascii=False))
            return 0 if result["post_restart_verified"] else 2
        result = client.reset(a.model,apply=a.apply,absorber_serviced=a.absorber_serviced,
                              confirm_serial=a.confirm_serial,request_id=a.request_id,
                              on_plan=lambda plan: print(json.dumps(plan,indent=2,ensure_ascii=False)))
        print(json.dumps(result,indent=2,ensure_ascii=False))
        return 0 if result["state"] in ("preview","no_change","memory_verified") else 2
    except (ServiceError,ValueError,OSError) as exc:
        note=delivery_note(reporter.record(opening_trace.body(exc))) if opening_trace is not None else ""
        print("BŁĄD:",str(exc)+note,file=sys.stderr)
        return 1
    finally:
        if transport:
            transport.close()

if __name__ == "__main__":
    raise SystemExit(main())
