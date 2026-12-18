# SPDX-License-Identifier: AGPL-3.0-or-later
"""Testable desktop workflow; no GUI or device I/O at import time."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import os

from printer_core.journal import JsonlJournal
from printer_core.models import ServiceError
from printer_core.profiles import normalize
from printer_core.snmp import SnmpTransport
from printer_core.transports import Simulator, UsbD4Transport
from .client import HttpApi, LicensedClient
from .diagnostic_trace import Trace, Reporter, delivery_note
from .common import SandboxProfiles, hex_id


@dataclass(frozen=True)
class Settings:
    server: str
    key: str = field(repr=False)
    transport: str = "sim"
    ip: str = ""
    insecure_sandbox: bool = False
    ca_file: str = ""
    model: str = "L3160"
    usb_index: int | None = None
    usbprint_path: str = field(default="", repr=False)


def plan_signature(plan):
    return (plan["mode"], tuple(sorted(plan["device"].items())),
            tuple((c["address"], c["before"], c["after"]) for c in plan["changes"]))


@dataclass(frozen=True)
class Preview:
    settings: Settings
    signature: tuple
    operation_id: str
    credits_remaining: int

    @property
    def device(self):
        return dict(self.signature[1])

    @property
    def changes(self):
        return self.signature[2]

    @property
    def changed_count(self):
        return sum(before != after for _, before, after in self.changes)


class DesktopController:
    def __init__(self, journal_dir="journals", *, api_factory=HttpApi,
                 transport_factory=None):
        self.journal_dir = journal_dir
        self.api_factory = api_factory
        self.transport_factory = transport_factory or self._transport
        self._native_transport = transport_factory is None

    def _api(self, settings):
        return self.api_factory(settings.server, settings.key,
                                ca_file=settings.ca_file or None,
                                insecure_sandbox=settings.insecure_sandbox)

    @staticmethod
    def _transport(settings, trace=None):
        if settings.transport == "sim":
            # Every new sandbox test starts at the same synthetic state.
            return Simulator(settings.model, SandboxProfiles(), lab_mode=True)
        if settings.transport == "usb":
            if settings.usbprint_path:
                if not settings.key.startswith("PSC-D-"):
                    raise ServiceError("USBPRINT jest dostępny wyłącznie w diagnostyce.")
                from printer_core.usb_print import Interface, interfaces, UsbPrintTransport
                interface = Interface.from_path(settings.usbprint_path)
                if interface is None or not any(d.path.lower()==interface.path.lower() for d in interfaces()):
                    raise ServiceError("USBPRINT: drukarka została odłączona. Odśwież listę.")
                return UsbPrintTransport(interface, trace)
            return UsbD4Transport(settings.usb_index)
        return SnmpTransport(settings.ip, os.getenv("PRINTER_SNMP_COMMUNITY", "public"))

    @contextmanager
    def _client(self, settings, trace=None):
        api = self._api(settings)
        # Only the server may approve a physical model/profile. The local
        # transport and the device identity must still pass all safety checks.
        if not normalize(settings.model) or settings.transport not in ("sim", "snmp", "usb"):
            raise ServiceError("Nieznany model lub typ połączenia.")
        if settings.transport == "sim":
            if normalize(settings.model) != "L3160":
                raise ServiceError("Dostępny jest symulator Epson L3160.")
            if not settings.key.startswith("PSC-S-"):
                raise ServiceError("Symulator wymaga klucza testowego (PSC-S).")
        elif not api.secure or not settings.key.startswith(("PSC-L-","PSC-D-")):
            raise ServiceError("Fizyczna drukarka wymaga HTTPS i klucza LIVE (PSC-L) lub diagnostycznego (PSC-D).")
        elif settings.transport == "snmp" and not settings.ip:
            raise ServiceError("Podaj lokalny adres IP drukarki.")
        if settings.usbprint_path and (settings.transport!="usb" or not settings.key.startswith("PSC-D-")):
            raise ServiceError("USBPRINT jest dostępny wyłącznie w diagnostyce.")
        transport = (self._transport(settings, trace) if self._native_transport and settings.usbprint_path
                     else self.transport_factory(settings))
        try:
            yield LicensedClient(api, transport, JsonlJournal(self.journal_dir))
        finally:
            transport.close()

    def balance(self, settings):
        api=self._api(settings)
        result=api.request("GET", "/v2/balance")
        if result.get("kind")=="diagnostic":
            Reporter(api,self.journal_dir).flush()
        return result

    def operation(self, settings, operation_id):
        return self._api(settings).request("POST", "/v2/operation",
                                           {"operation_id": hex_id(operation_id)})

    def diagnose(self, settings, *, expected_serial=None):
        if not settings.key.startswith("PSC-D-") or settings.transport not in ("snmp","usb"):
            raise ServiceError("Diagnostyka wymaga kodu PSC-D i fizycznej drukarki.")
        entered=False
        trace=Trace(settings.transport)
        trace.stage="transport_open"
        try:
            with self._client(settings,trace=trace) as client:
                entered=True
                result=client.diagnose(settings.model,expected_serial=expected_serial,
                                       transport_name=settings.transport,
                                       **({"trace":trace,"defer_success_report":True} if settings.usbprint_path else {}))
                trace.stage="transport_close"
            reason=result.pop("_diagnostic_reason",None)
            if reason:
                trace.stage="result"
                result["diagnostic_delivery"]=self.diagnostic_failure(settings,trace,reason=reason)
            return result
        except Exception as exc:
            if entered and trace.stage!="transport_close":
                raise
            delivery=self.diagnostic_failure(settings,trace,exc)
            raise ServiceError(str(exc)+delivery_note(delivery)) from exc

    def diagnostic_failure(self, settings, trace, exc=None, *, unavailable=(), reason=None):
        """Only for an authenticated diagnostic code; never sends reset commands."""
        if not settings.key.startswith("PSC-D-"):
            return "lost"
        return Reporter(self._api(settings),self.journal_dir).record(trace.body(exc,unavailable=unavailable,reason=reason))

    def preview(self, settings, *, expected_serial=None):
        if settings.key.startswith("PSC-D-"):
            raise ServiceError("Kod diagnostyczny wymaga trybu odczytu.")
        plans = []
        with self._client(settings) as client:
            def check(plan):
                if expected_serial is not None and plan["device"]["serial"] != expected_serial:
                    raise ServiceError("Wybrana drukarka zmieniła się. Wyszukaj ją ponownie.")
                plans.append(plan)
            client.reset(settings.model, expected_serial=expected_serial, on_plan=check)
        plan = plans[0]
        return Preview(settings, plan_signature(plan), plan["operation_id"],
                       plan["credits_remaining"])

    def apply(self, settings, preview, *, physically_replaced=False,
              confirmed=False, on_operation=lambda operation_id: None):
        if settings.key.startswith("PSC-D-"):
            raise ServiceError("Kod diagnostyczny nie zezwala na zapis EEPROM.")
        if preview is None or preview.settings != settings:
            raise ServiceError("Ustawienia zmieniły się. Najpierw wykonaj nowy podgląd.")
        if not confirmed:
            raise ServiceError("Anulowano bez zapisu.")
        if settings.transport != "sim" and not physically_replaced:
            raise ServiceError("Przed resetem potwierdź fizyczną wymianę absorbera.")
        if not preview.changed_count:
            raise ServiceError("Nie ma zmian do zapisania. Nie zużyto kredytu.")

        def guard(plan):
            # This callback runs before authorization or any device write.
            if plan_signature(plan) != preview.signature:
                raise ServiceError("Stan lub tożsamość drukarki zmieniły się. Wykonaj nowy podgląd.")
            on_operation(plan["operation_id"])

        with self._client(settings) as client:
            return client.reset(settings.model, apply=True,
                                absorber_serviced=physically_replaced,
                                confirm_serial=preview.device["serial"],
                                expected_serial=preview.device["serial"],
                                on_plan=guard)

    def confirm(self, settings, operation_id, *, restart_confirmed=False):
        if settings.key.startswith("PSC-D-") or settings.transport not in ("snmp", "usb") or not restart_confirmed:
            raise ServiceError("Potwierdź ponowne uruchomienie fizycznej drukarki.")
        with self._client(settings) as client:
            return client.confirm(settings.model, hex_id(operation_id),
                                  restart_confirmed=True)
