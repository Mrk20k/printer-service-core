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

def main(argv=None):
    p=ArgumentParser(description="Printer Service Core v0.1.0 — Epson")
    p.add_argument("action",choices=("models","usb-list","identify","status","plan","reset"))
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
            for i,name in UsbD4Transport.list_devices():
                print(f"{i}\t{name}")
            return 0
        if a.action!="identify" and not a.model:
            p.error("--model jest wymagany, aby uniemożliwić wybór niewłaściwego profilu")
        if a.fault and a.transport!="sim":
            p.error("--fault działa tylko w symulatorze")
        if a.transport=="sim":
            transport=Simulator(a.model or "L3150",repo,fault=a.fault)
        elif a.transport=="usb":
            transport=UsbD4Transport(a.usb_index)
        else:
            if not a.ip:p.error("SNMP wymaga adresu --ip")
            transport=SnmpTransport(a.ip,os.getenv("PRINTER_SNMP_COMMUNITY","public"))
        if a.action=="identify":
            print(json.dumps(asdict(transport.identify()),ensure_ascii=False,indent=2))
            return 0
        engine=ResetEngine(transport,repo,JsonlJournal(a.journal_dir))
        if a.action=="status":
            print(engine.raw_status(a.model).hex(" "))
            return 0
        plan=engine.prepare(a.model)
        out={"operation_id":plan.operation_id,"device":asdict(plan.identity),"simulated":plan.simulated,
             "completion_review":plan.completion_review,"target_cells":len(plan.changes),
             "changes":[{"address":x,"before":y,"after":z} for x,y,z in plan.changes]}
        print(json.dumps(out,ensure_ascii=False,indent=2))
        if a.action!="reset" or not a.apply:
            print("TRYB PLANU: nie wysłano poleceń zapisu.")
            return 0
        result=engine.execute(plan,absorber_serviced=a.absorber_serviced,
                              confirmed_serial=a.confirm_serial or "")
        print(json.dumps(asdict(result),ensure_ascii=False,indent=2))
        if result.state=="memory_verified":
            print("Zweryfikowano pamięć. Uruchom ponownie fizyczną drukarkę i sprawdź status; to nie dowód skasowania blokady.")
            return 0
        return 2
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
