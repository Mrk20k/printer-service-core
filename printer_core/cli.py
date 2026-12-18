# SPDX-License-Identifier: AGPL-3.0-or-later
from argparse import ArgumentParser
from dataclasses import asdict
import json
import sys
import os
from .profiles import TomlProfiles, normalize
from .models import ServiceError
from .engine import ResetEngine
from .journal import JsonlJournal
from .transports import Simulator, UsbD4Transport
from .snmp import SnmpTransport
from .lab import LabEngine, load_snapshot
from .status import decode_st2
from . import __version__

def _show_plan(plan):
    out={"operation_id":plan.operation_id,"device":asdict(plan.identity),"simulated":plan.simulated,
         "completion_review":plan.completion_review,"target_cells":len(plan.changes),
         "changes":[{"address":x,"before":y,"after":z} for x,y,z in plan.changes]}
    print(json.dumps(out,ensure_ascii=False,indent=2))

def _show_result(result):
    print(json.dumps(asdict(result),ensure_ascii=False,indent=2))
    if result.state=="memory_verified":
        print("Zweryfikowano pamięć. Dla fizycznej drukarki wykonaj restart i sprawdź status; to nie dowód skasowania blokady.")
        return 0
    return 2

def main(argv=None):
    p=ArgumentParser(description=f"Printer Service Core v{__version__} — Epson")
    p.add_argument("--version",action="version",version=__version__)
    p.add_argument("action",choices=("models","usb-list","identify","status","plan","reset","backup","restore","simulate-overflow","lab-cycle"))
    p.add_argument("--model")
    p.add_argument("--transport",choices=("sim","usb","snmp"),default="sim")
    p.add_argument("--ip")
    p.add_argument("--usb-index",type=int)
    p.add_argument("--apply",action="store_true",help="Dopiero ta opcja zezwala na wykonanie planu")
    p.add_argument("--absorber-serviced",action="store_true")
    p.add_argument("--confirm-serial")
    p.add_argument("--journal-dir",default="journals")
    p.add_argument("--fault", choices=("read","disconnect","ignored"),help="Wyłącznie dla symulatora")
    p.add_argument("--filter",default="")
    p.add_argument("--backup-file",help="Ścieżka do kopii JSON; nie zostanie nadpisana")
    p.add_argument("--no-printing-since-backup",action="store_true",help="Przywracanie na sprzęcie: od wykonania kopii nie drukowano ani nie czyszczono głowicy")
    p.add_argument("--decoded",action="store_true",help="Dla status: zdekodowana odpowiedź ST2 zamiast HEX")
    a=p.parse_args(argv)
    transport=None
    try:
        repo=TomlProfiles()
        if a.action=="models":
            for name,state in repo.list_models():
                if a.filter.upper() in name:
                    print(f"{name}\t{state}")
            return 0
        if a.action=="usb-list":
            devices = UsbD4Transport.list_devices()
            for i,name in devices:
                print(f"{i}\t{name}")
            if not devices:
                print("Nie znaleziono obsługiwanego interfejsu USB Epson. Sprawdź kabel i sterownik EPSON Utility.")
            return 0
        if a.action!="identify" and not a.model:
            p.error("--model jest wymagany, aby uniemożliwić wybór niewłaściwego profilu")
        if a.action in ("backup","restore","lab-cycle") and not a.backup_file:
            p.error("Ta operacja wymaga --backup-file")
        if a.action in ("simulate-overflow","lab-cycle") and a.transport!="sim":
            p.error("Sztuczne przepełnienie i pełny cykl są wyłącznie symulowane")
        if a.fault and a.transport!="sim":
            p.error("--fault działa tylko w symulatorze")
        if a.transport=="sim":
            lab_mode = a.action in ("lab-cycle","simulate-overflow") or (
                a.action in ("backup","restore") and normalize(a.model) == "L3160")
            transport=Simulator(a.model or "L3150",repo,fault=a.fault,lab_mode=lab_mode)
        elif a.transport=="usb":
            transport=UsbD4Transport(a.usb_index)
        else:
            if not a.ip:p.error("SNMP wymaga adresu --ip")
            transport=SnmpTransport(a.ip,os.getenv("PRINTER_SNMP_COMMUNITY","public"))
        if a.action=="identify":
            print(json.dumps(asdict(transport.identify()),ensure_ascii=False,indent=2))
            return 0
        engine_class = LabEngine if a.action in ("backup","restore","simulate-overflow","lab-cycle") else ResetEngine
        engine=engine_class(transport,repo,JsonlJournal(a.journal_dir))
        if a.action=="status":
            raw=engine.raw_status(a.model)
            if a.decoded:
                print(json.dumps({"simulated":transport.simulated, **decode_st2(raw)},ensure_ascii=False,indent=2))
            else:
                print(raw.hex(" "))
            return 0
        if a.action=="backup":
            snapshot=engine.backup(a.model,a.backup_file)
            print(json.dumps({"backup_file":a.backup_file, **snapshot.document()},ensure_ascii=False,indent=2))
            print("KOPIA: nie wysłano poleceń zapisu EEPROM.")
            return 0
        if a.action=="lab-cycle":
            if not a.apply:
                print("TRYB PLANU: cykl backup → reset → sztuczne przepełnienie → reset → przywrócenie; wyłącznie symulator.")
                return 0
            print(json.dumps(engine.cycle(a.model,a.backup_file,confirmed_serial=a.confirm_serial or ""),ensure_ascii=False,indent=2))
            return 0
        if a.action=="restore":
            snapshot=load_snapshot(a.backup_file)
            plan=engine.preview_restore(a.model,snapshot)
            _show_plan(plan)
            if not a.apply:
                print("TRYB PLANU: nie wysłano poleceń zapisu.")
                return 0
            return _show_result(engine.restore(plan,snapshot,confirmed_serial=a.confirm_serial or "",
                                absorber_serviced=a.absorber_serviced,
                                no_printing_since_backup=a.no_printing_since_backup))
        if a.action=="simulate-overflow":
            plan=engine.preview_overflow(a.model)
            _show_plan(plan)
            if not a.apply:
                print("TRYB PLANU: nie wysłano poleceń zapisu.")
                return 0
            result=engine.overflow(plan,confirmed_serial=a.confirm_serial or "")
            code=_show_result(result)
            if code==0:
                print(json.dumps({"simulated":True, **decode_st2(engine.raw_status(a.model))},ensure_ascii=False,indent=2))
            return code
        plan=engine.prepare(a.model)
        _show_plan(plan)
        if a.action!="reset" or not a.apply:
            print("TRYB PLANU: nie wysłano poleceń zapisu.")
            return 0
        return _show_result(engine.execute(plan,absorber_serviced=a.absorber_serviced,
                                          confirmed_serial=a.confirm_serial or ""))
    except (ServiceError,ValueError,OSError) as exc:
        print(f"BŁĄD: {exc}",file=sys.stderr)
        return 1
    finally:
        if transport:
            try:transport.close()
            except Exception:
                print("Uwaga: zamknięcie połączenia nie powiodło się.",file=sys.stderr)

if __name__=="__main__":
    raise SystemExit(main())
