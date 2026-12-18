# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-rendered admin pages. Escape every database- and user-derived value."""
import contextlib
from datetime import datetime
import html
import json
from urllib.parse import urlencode

PAGE_SIZE = 30


def e(value):
    return html.escape(str(value) if value is not None else "—", quote=True)


def date(value):
    return datetime.fromtimestamp(value).strftime("%d.%m.%Y %H:%M") if value is not None else "—"


def billing_label(value):
    return {"held":"Zarezerwowane", "settled":"Rozliczone", "released":"Zwrócone", None:"Bez obciążenia", "none":"Bez obciążenia"}.get(value,value)


def badge(value, label=None):
    style = {"held":"amber","settled":"green","released":"blue","live":"blue","sandbox":"gray","diagnostic":"blue","active":"green","revoked":"gray","realized":"blue","return":"amber","pending":"amber","completed":"green","verified":"green","pilot":"blue","added":"gray","cancelled":"gray","inconclusive":"amber"}.get(value,"gray")
    return f'<span class="badge {style}">{e(label if label is not None else billing_label(value))}</span>'


def hidden(name, value):
    return f'<input type="hidden" name="{e(name)}" value="{e(value)}">'


def form_start(csrf, action, **fields):
    return '<form method="post" action="/action">' + hidden("csrf",csrf) + hidden("action",action) + "".join(hidden(k,v) for k,v in fields.items())


def notice(message, style="success"):
    return f'<div role="status" class="notice {style}">{e(message)}</div>' if message else ""


def layout(title, page, content, csrf=None):
    if csrf is None:
        body = '<main class="login-wrap">'+content+'</main>'
    else:
        nav = [("overview","/","Przegląd"),("licenses","/licenses","Licencje"),("printers","/printers","Drukarki"),("diagnostics","/diagnostics","Diagnostyka"),("operations","/operations","Operacje"),("complaints","/complaints","Reklamacje"),("reservations","/reservations","Nieudane resety")]
        links = "".join(f'<a href="{url}" class="{"selected" if page==key or page=="license" and key=="licenses" else ""}">{name}</a>' for key,url,name in nav)
        body = f'<aside><div class="brand"><div class="brand-mark">P</div><div>Printer Service<small>Panel administratora</small></div></div><nav>{links}</nav><div class="aside-bottom"><span class="local-dot"></span> Dostęp lokalny{form_start(csrf,"logout")}<button class="logout">Wyloguj</button></form></div></aside><main class="workspace"><header class="topbar"><span>Printer Pampers Reset</span><span class="local-tag">Administrator</span></header><div class="content">{content}</div></main>'
    return f'<!doctype html><html lang="pl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(title)} — Printer Service</title><link rel="stylesheet" href="/style.css"><script defer src="/admin.js"></script></head><body>{body}</body></html>'


def login(csrf, error):
    return layout("Logowanie", "", f'<section class="login-card"><div class="brand-mark">P</div><h1>Panel administratora</h1><p class="muted">Printer Pampers Reset · dostęp lokalny</p>{notice(error,"error")}<form method="post" action="/login">{hidden("csrf",csrf)}<label>Hasło administratora<input type="password" name="password" autocomplete="current-password" maxlength="256" autofocus required></label><button class="primary full">Zaloguj się</button></form></section>')


def heading(title, sub="", action=""):
    return f'<div class="heading"><div><h1>{e(title)}</h1><p class="muted">{e(sub) if sub else ""}</p></div>{action}</div>'


def table(heads, rows, empty):
    if not rows:
        return f'<div class="empty">{e(empty)}</div>'
    return '<div class="table-wrap"><table><thead><tr>' + "".join(f'<th>{e(x)}</th>' for x in heads) + '</tr></thead><tbody>' + "".join('<tr>'+"".join(f'<td>{x}</td>' for x in row)+'</tr>' for row in rows) + '</tbody></table></div>'


def stat(label, value, note=""):
    return f'<div class="stat"><span>{e(label)}</span><strong>{e(value)}</strong><small>{e(note)}</small></div>'


def license_link(id, label=None):
    return f'<a class="record-link" href="/license/{e(id)}">{e(label or id[:12])}</a>'


def issue_form(csrf):
    return f'''<section class="panel issue"><h2>Wystaw nowy kod</h2>{form_start(csrf,"issue")}
    <div class="form-grid"><label>Rodzaj licencji<select name="kind"><option value="live">LIVE — fizyczne drukarki</option><option value="sandbox">Sandbox — testowa</option></select></label>
    <label>Liczba użyć<input type="number" name="credits" min="1" max="100000" value="1" required></label>
    <label>Numer zamówienia Allegro<input name="order_ref" maxlength="128" placeholder="allegro:123456"></label>
    <label>Etykieta (opcjonalna)<input name="label" maxlength="128" placeholder="np. sprzedaz-01"></label></div>
    <div class="form-footer"><small>Numer zamówienia musi być unikalny. Kod będzie widoczny tylko po wystawieniu.</small><button class="primary">Generuj kod</button></div></form></section>'''


def diagnostic_issue_form(csrf):
    return f'''<section class="panel issue"><h2>Wystaw klucz diagnostyczny</h2>{form_start(csrf,"issue_diagnostic")}
    <label>Etykieta (opcjonalna)<input name="label" maxlength="128" placeholder="np. sprawdzenie drukarki klienta"></label>
    <div class="form-footer"><small>Odczyt rzeczywistej drukarki bez zapisu, bez użyć resetu. Kod można dezaktywować.</small>
    <button class="primary">Generuj kod diagnostyczny</button></div></form></section>'''


def issued_card(issued):
    if not issued:
        return ""
    title = "Kod diagnostyczny" if issued["kind"]=="diagnostic" else "Kod testu fizycznego" if issued.get("pilot_model") else "Kod gotowy do wysłania"
    info = ("Wyłącznie do kontrolowanego testu przypisanej drukarki; nie wysyłaj jako kodu sprzedażowego."
            if issued.get("pilot_model") else "Skopiuj i przekaż klientowi.")
    if issued["kind"]=="diagnostic":
        info = "Kod umożliwia tylko odczyt. Nie pozwala na reset ani zużycie użycia."
    return f'''<section class="panel issued"><h2>{e(title)}</h2><p>{e(info)} Po opuszczeniu tej strony nie będzie można odczytać tego kodu z bazy.</p>
    <div class="copy-row"><input readonly id="new-key" value="{e(issued["key"])}" aria-label="Nowy kod licencji"><button type="button" class="primary" id="copy-key">Kopiuj kod</button></div>
    <p class="muted">Użycia: {e(issued["credits"])} · {e(issued["kind"])} · Zamówienie: {e(issued["order_ref"])}</p>{license_link(issued["license_id"],"Pokaż szczegóły licencji")}</section>'''


# Return takes precedence over manual deactivation, then automatic utilization.
# A reserved credit is not a successful reset until it has been settled.
LICENSE_STATUS_SQL = """CASE WHEN ar.license_id IS NOT NULL THEN 'return'
 WHEN l.active=0 THEN 'revoked'
 WHEN l.diagnostic=1 THEN 'active'
 WHEN l.credits=0 AND NOT EXISTS (
   SELECT 1 FROM operations o JOIN reservations r ON r.operation_id=o.id
   WHERE o.license_id=l.id AND r.state='held'
 ) THEN 'realized' ELSE 'active' END"""
LICENSE_KIND_SQL = "CASE WHEN l.diagnostic=1 THEN 'diagnostic' ELSE l.kind END"
LICENSE_SQL = """SELECT l.id,"""+LICENSE_KIND_SQL+""" AS kind,l.credits,l.active,l.label,l.created,ord.reference AS order_ref,
 (SELECT count(*) FROM operations o JOIN reservations r ON r.operation_id=o.id WHERE o.license_id=l.id AND r.state='held') AS reserved,
 (SELECT count(*) FROM operations o JOIN reservations r ON r.operation_id=o.id WHERE o.license_id=l.id AND r.state='settled') AS spent,
 pp.license_id AS pilot_license, ar.state AS return_state,ar.reason AS return_reason,ar.created AS return_created,
 ar.completed AS return_completed,ar.completion_note,
 """+LICENSE_STATUS_SQL+""" AS license_status
 FROM licenses l LEFT JOIN orders ord ON ord.license_id=l.id
 LEFT JOIN admin_returns ar ON ar.license_id=l.id LEFT JOIN printer_pilots pp ON pp.license_id=l.id"""
LICENSE_LABELS = {"active":"Aktywna","realized":"Zrealizowana","return":"Zwrot","revoked":"Nieaktywna"}
RETURN_LABELS = {"pending":"Niezrealizowana","completed":"Zrealizowana"}

OP_SQL = """SELECT o.id,o.license_id,o.mode,o.identity,o.state,o.created,o.issued_expires,o.verified_count,o.changed_count,
 r.state AS billing_state,r.reason AS billing_reason,r.verification,r.updated,ord.reference AS order_ref
 FROM operations o LEFT JOIN reservations r ON r.operation_id=o.id LEFT JOIN orders ord ON ord.license_id=o.license_id"""


def license_rows(rows):
    result = []
    for r in rows:
        status = badge(r["license_status"], LICENSE_LABELS[r["license_status"]])
        if r["return_state"]:
            status += f'<small class="under">{e(RETURN_LABELS[r["return_state"]])}</small>'
        result.append([license_link(r["id"],r["order_ref"] or r["label"] or r["id"][:12])+
             f'<small class="under mono">{e(r["id"][:12])}</small>',
             badge(r["kind"],"Diagnostyczna" if r["kind"]=="diagnostic" else "Test fizyczny" if r["pilot_license"] else "LIVE" if r["kind"]=="live" else "Sandbox"),status,
             "—" if r["kind"]=="diagnostic" else str(r["credits"]),str(r["reserved"]),str(r["spent"]),date(r["created"]),
             f'<a href="/license/{e(r["id"])}">Szczegóły</a>'])
    return result


LICENSE_HEAD = ["Licencja / zamówienie","Typ","Status","Pozostałe","Rezerwacje","Zużyte","Utworzono",""]


def return_request_form(r, csrf):
    return f'''<section class="panel" id="return-panel"><h2>Zgłoś zwrot</h2>
    <p class="muted">Dodaj reklamację dotyczącą tej licencji. Kod zostanie zablokowany dla kolejnych resetów, a saldo i historia pozostaną zachowane. Zwrot środków wykonujesz oddzielnie. Wcześniej wydanych poleceń nie można cofnąć.</p>
    {form_start(csrf,"request_return",license_id=r["id"])}
    <label>Powód zwrotu<input name="reason" maxlength="500" required placeholder="np. klient zrezygnował z zakupu"></label>
    <label class="check"><input type="checkbox" name="confirm" value="yes" required> Potwierdzam zgłoszenie zwrotu i blokadę dalszego korzystania z kodu.</label>
    <button class="danger">Zgłoś zwrot</button></form></section>'''


def return_completion_form(r, csrf):
    return f'''<details><summary>Rozpatrz zwrot</summary>{form_start(csrf,"complete_return",license_id=r["id"])}
        <label>Notatka (opcjonalna)<input name="completion_note" maxlength="500" placeholder="np. zwrot potwierdzony na Allegro"></label>
        <label class="check"><input type="checkbox" name="confirm" value="yes" required> Potwierdzam, że zwrot środków został obsłużony poza panelem.</label>
        <button class="primary">Oznacz jako zrealizowaną</button></form></details>'''


def return_rows(rows, csrf):
    result=[]
    for r in rows:
        amounts = f'Pozostałe: {e(r["credits"])}<small class="under">Zużyte: {e(r["spent"])} · Rezerwacje: {e(r["reserved"])}</small>'
        status = badge(r["return_state"], RETURN_LABELS[r["return_state"]])
        if r["return_completed"] is not None:
            status += f'<small class="under">{date(r["return_completed"])}</small>'
        if r["completion_note"]:
            status += f'<small class="under">{e(r["completion_note"])}</small>'
        result.append([license_link(r["id"],r["order_ref"] or r["label"]) +
                       f'<small class="under mono">{e(r["id"][:12])}</small>',
                       badge(r["kind"],"LIVE" if r["kind"]=="live" else "Sandbox"),
                       date(r["return_created"]),e(r["return_reason"]),amounts,status,
                       return_completion_form(r,csrf) if r["return_state"]=="pending" else "—"])
    return result


RETURN_HEAD = ["Licencja / zamówienie","Typ","Zgłoszono","Powód","Użycia","Status reklamacji","Obsługa"]


def op_rows(rows, csrf, actions=False):
    result = []
    for r in rows:
        ident = json.loads(r["identity"])
        state = {"prepared":"Przygotowana","issued":"Wydano polecenia","no_change":"Brak zmian","memory_verified":"Pamięć zweryfikowana","interrupted":"Przerwana","not_attempted":"Nie rozpoczęto"}.get(r["state"],r["state"])
        operation = f'<span class="mono" title="{e(r["id"])}">{e(r["id"][:12])}</span><small class="under">{date(r["created"])}</small>'
        if r["issued_expires"] is not None and r["billing_state"] == "held":
            operation += f'<small class="under">Plan do: {date(r["issued_expires"])}</small>'
        device = e(ident["model"])+f'<small class="under mono">{e(ident["serial"])}</small>'
        billing = badge(r["billing_state"])+f'<small class="under">{e(r["billing_reason"] or "")}</small>'
        verification = f'<small class="under">Sprawdzono: {e(r["verified_count"])} / {e(r["changed_count"])}</small>' if r["verified_count"] is not None else ""
        if r["mode"]=="diagnostic":
            state = "Odczyt potwierdzony" if r["state"]=="no_change" else "Diagnostyka rozpoczęta"
            verification = ""
        row = [operation,license_link(r["license_id"],r["order_ref"]),device,badge(r["mode"],"Diagnostyka" if r["mode"]=="diagnostic" else r["mode"]),e(state)+verification,billing]
        if actions:
            row.append(f'''<details><summary>Rozpatrz</summary>{form_start(csrf,"resolve",operation_id=r["id"])}
                <label>Decyzja<select name="decision"><option value="release">Zwróć użycie klientowi</option><option value="settle">Rozlicz użycie</option></select></label>
                <label>Uzasadnienie<input name="reason" maxlength="256" required></label>
                <label class="check"><input type="checkbox" name="confirm" value="yes" required> Potwierdzam po sprawdzeniu wyniku.</label>
                <button class="primary">Zapisz decyzję</button></form></details>''')
        result.append(row)
    return result


OP_HEAD = ["Operacja / data","Licencja","Drukarka","Tryb","Wynik","Rozliczenie"]


def filters(path, query, options, placeholder):
    fields = ""
    for name,label,choices in options:
        opts = "".join(f'<option value="{e(v)}" {"selected" if query.get(name,"")==v else ""}>{e(t)}</option>' for v,t in choices)
        fields += f'<label>{e(label)}<select name="{e(name)}">{opts}</select></label>'
    return f'<form class="filters" method="get" action="{path}"><label class="search">Szukaj<input name="q" value="{e(query.get("q","")[:128])}" placeholder="{e(placeholder)}" maxlength="128"></label>{fields}<button>Filtruj</button><a class="clear" href="{path}">Wyczyść</a></form>'


def page_number(query):
    try:
        return max(1,min(100000,int(query.get("page","1"))))
    except ValueError:
        return 1


def pagination(path, query, page, more):
    def link(n,label):
        params = {k:query[k][:128] for k in ("q","kind","state") if k in query}
        params["page"] = n
        return f'<a class="button" href="{path}?{e(urlencode(params))}">{label}</a>'
    return f'<div class="pagination">{link(page-1,"← Poprzednia") if page>1 else ""}<span>Strona {page}</span>{link(page+1,"Następna →") if more else ""}</div>'


def render(service, page, csrf, query, *, license_id="", issued=None, message="", error=""):
    prefix = notice(message)+notice(error,"error")+issued_card(issued)
    with contextlib.closing(service._connect()) as db:
        # Keep each rendered view internally consistent while API writes concurrently.
        db.execute("BEGIN")
        if page == "overview":
            sums = db.execute("SELECT COUNT(*) AS n,coalesce(sum(CASE WHEN active=1 THEN credits ELSE 0 END),0) AS available FROM licenses").fetchone()
            counts = dict(db.execute("SELECT state,count(*) FROM reservations GROUP BY state"))
            recent = db.execute(OP_SQL+" ORDER BY o.created DESC,o.id LIMIT 8").fetchall()
            content = heading("Przegląd","Stan licencji i rozliczeń",'<a class="button primary" href="/licenses">+ Wystaw kod</a>')+prefix
            content += '<div class="stats">'+stat("Wystawione licencje",sums["n"],"LIVE, sandbox i diagnostyczne")+stat("Dostępne użycia",sums["available"],"Aktywne licencje")+stat("Rozliczone użycia",counts.get("settled",0),"LIVE i sandbox")+stat("Rezerwacje",counts.get("held",0),"W tym oczekujące na weryfikację")+'</div>'
            pending = db.execute("SELECT COUNT(*) FROM admin_returns WHERE state='pending'").fetchone()[0]
            if pending:
                content += f'<section class="panel"><div class="section-head"><h2>Zwroty do obsługi: {e(pending)}</h2><a href="/complaints?state=pending">Przejdź do reklamacji →</a></div></section>'
            content += '<section class="panel"><div class="section-head"><h2>Ostatnie operacje</h2><a href="/operations">Wszystkie operacje →</a></div>'+table(OP_HEAD,op_rows(recent,csrf),"Brak operacji.")+'</section>'
        elif page == "printers":
            content = printer_page(service, db, csrf, query, prefix)
        elif page == "diagnostics":
            p=page_number(query)
            q=query.get("q","")[:128].lower()
            rows=db.execute("SELECT * FROM diagnostic_failures WHERE instr(lower(id||' '||license_id||' '||payload),?)>0 OR ?='' "
                            "ORDER BY created DESC,id LIMIT ? OFFSET ?",(q,q,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
            content=heading("Diagnostyka","Nieudane lub niepełne testy oraz próby USBPRINT fizycznych drukarek. Raporty klienta są materiałem do analizy, nie dowodem poprawnego resetu.")+prefix
            content+='<section class="panel">'+filters("/diagnostics",query,[],"Model, numer seryjny, etap lub ID")
            content+=table(["Data","Licencja","Urządzenie","Połączenie","Wynik","Dane"],[diagnostic_row(row) for row in rows[:PAGE_SIZE]],"Brak raportów diagnostycznych.")
            content+=pagination("/diagnostics",query,p,len(rows)>PAGE_SIZE)+'</section>'
        elif page == "licenses":
            p = page_number(query)
            q,kind,state = query.get("q","")[:128].lower(),query.get("kind",""),query.get("state","")
            where = ["instr(lower(l.id||' '||l.label||' '||coalesce(ord.reference,'')),?)>0 OR ?=''"]
            params = [q,q]
            if kind in ("live","sandbox","diagnostic"):
                where.append("("+LICENSE_KIND_SQL+")=?"); params.append(kind)
            if state in LICENSE_LABELS:
                where.append("("+LICENSE_STATUS_SQL+")=?"); params.append(state)
            rows = db.execute(LICENSE_SQL+" WHERE "+" AND ".join("("+x+")" for x in where)+" ORDER BY l.created DESC,l.id LIMIT ? OFFSET ?", (*params,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
            content = heading("Licencje","Wystawiaj kody i kontroluj saldo klientów.")+prefix+issue_form(csrf)+diagnostic_issue_form(csrf)
            content += '<section class="panel"><h2>Wystawione licencje</h2>'+filters("/licenses",query,[("kind","Typ",[("","Wszystkie"),("live","LIVE"),("sandbox","Sandbox"),("diagnostic","Diagnostyczna")]),("state","Status",[("","Wszystkie"),("active","Aktywna"),("realized","Zrealizowana"),("return","Zwrot"),("revoked","Nieaktywna")])],"Zamówienie, etykieta lub ID")+table(LICENSE_HEAD,license_rows(rows[:PAGE_SIZE]),"Brak pasujących licencji.")+pagination("/licenses",query,p,len(rows)>PAGE_SIZE)+'</section>'
        elif page == "complaints":
            p = page_number(query)
            q,kind,state = query.get("q","")[:128].lower(),query.get("kind",""),query.get("state","")
            where = ["ar.license_id IS NOT NULL","(instr(lower(l.id||' '||l.label||' '||coalesce(ord.reference,'')||' '||ar.reason),?)>0 OR ?='')"]
            params = [q,q]
            if kind in ("live","sandbox","diagnostic"):
                where.append("("+LICENSE_KIND_SQL+")=?"); params.append(kind)
            if state in RETURN_LABELS:
                where.append("ar.state=?"); params.append(state)
            rows = db.execute(LICENSE_SQL+" WHERE "+" AND ".join(where)+" ORDER BY ar.created DESC,l.id LIMIT ? OFFSET ?",(*params,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
            counts = dict(db.execute("SELECT state,count(*) FROM admin_returns GROUP BY state"))
            content = heading("Reklamacje","Ręcznie zgłoszone zwroty licencji i historia ich obsługi.",
                              '<a class="button primary" href="/licenses">+ Dodaj reklamację (wybierz licencję)</a>')+prefix
            content += '<div class="stats return-stats">'+stat("Niezrealizowane",counts.get("pending",0))+stat("Zrealizowane",counts.get("completed",0))+'</div>'
            content += '<section class="panel"><h2>Zwroty licencji</h2>'+filters("/complaints",query,[
                ("kind","Typ",[("","Wszystkie"),("live","LIVE"),("sandbox","Sandbox"),("diagnostic","Diagnostyczna")]),
                ("state","Status reklamacji",[("","Wszystkie"),("pending","Niezrealizowana"),("completed","Zrealizowana")])],
                "Zamówienie, etykieta, ID lub powód")+table(RETURN_HEAD,return_rows(rows[:PAGE_SIZE],csrf),"Brak zgłoszonych zwrotów.")+pagination("/complaints",query,p,len(rows)>PAGE_SIZE)+'</section>'
            content += '<p class="muted">Nieudane lub przerwane resety? <a href="/reservations">Przejdź do nieudanych resetów →</a></p>'
        elif page in ("operations","reservations"):
            p = page_number(query)
            q,kind,state = query.get("q","")[:128].lower(),query.get("kind",""),query.get("state","")
            where=["(instr(lower(o.id||' '||o.license_id||' '||o.identity||' '||coalesce(ord.reference,'')),?)>0 OR ?='')"]; params=[q,q]
            if kind in ("live","sandbox","diagnostic"):
                where.append("o.mode=?"); params.append(kind)
            reservations = page=="reservations"
            if reservations:
                where.append("r.state='held' AND r.legacy=0")
            elif state in ("held","settled","released","none"):
                where.append("coalesce(r.state,'none')=?"); params.append(state)
            rows = db.execute(OP_SQL+" WHERE "+" AND ".join(where)+" ORDER BY o.created DESC,o.id LIMIT ? OFFSET ?",(*params,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
            content = heading("Nieudane resety" if reservations else "Operacje",
                              "Nieudane lub jeszcze niepotwierdzone próby resetowania. Zwrot użycia dopiero po sprawdzeniu wyniku." if reservations else "Historia prób resetowania i stan rozliczeń.")+prefix
            opts = [("kind","Tryb",[("","Wszystkie"),("live","LIVE"),("sandbox","Sandbox"),("diagnostic","Diagnostyczna")])]
            if not reservations:
                opts.append(("state","Rozliczenie",[("","Wszystkie"),("held","Zarezerwowane"),("settled","Rozliczone"),("released","Zwrócone"),("none","Bez obciążenia")]))
            content += '<section class="panel">'+filters("/"+page,query,opts,"Drukarka, numer seryjny, zamówienie lub ID")+table(OP_HEAD+(["Decyzja"] if reservations else []),op_rows(rows[:PAGE_SIZE],csrf,reservations),"Brak pasujących operacji.")+pagination("/"+page,query,p,len(rows)>PAGE_SIZE)+'</section>'
        else:
            row = db.execute(LICENSE_SQL+" WHERE l.id=?", (license_id,)).fetchone()
            if row is None:
                content = heading("Nie znaleziono licencji")+'<a href="/licenses">Wróć do licencji</a>'
            else:
                r = row
                ledger = db.execute("SELECT delta,reason,created,operation_id FROM ledger WHERE license_id=? ORDER BY id DESC LIMIT 100",(license_id,)).fetchall()
                ops = db.execute(OP_SQL+" WHERE o.license_id=? ORDER BY o.created DESC,o.id LIMIT 30",(license_id,)).fetchall()
                content = '<a href="/licenses">← Licencje</a>'+heading(r["order_ref"] or r["label"] or "Szczegóły licencji",r["id"])+prefix
                if r["label"]:
                    content += f'<p class="muted license-label">Etykieta: {e(r["label"])}</p>'
                content += '<div class="stats">'+stat("Pozostałe",r["credits"])+stat("Zarezerwowane",r["reserved"])+stat("Zużyte",r["spent"])+stat("Status",LICENSE_LABELS[r["license_status"]],r["kind"])+'</div>'
                if r["return_state"]:
                    content += '<section class="panel"><h2>Reklamacja licencji</h2>'+badge(r["return_state"],RETURN_LABELS[r["return_state"]])+f'<p class="muted">Zgłoszono: {date(r["return_created"])} · Powód: {e(r["return_reason"])}</p><p><a href="/complaints?q={e(r["id"])}">Przejdź do reklamacji →</a></p></section>'
                elif not r["pilot_license"] and r["kind"]!="diagnostic":
                    content += return_request_form(r,csrf)
                if r["pilot_license"]:
                    content += '<section class="panel"><h2>Kod testu fizycznego</h2><p>Nie jest zamówieniem klienta. Zarządzaj testem w katalogu drukarek.</p><a href="/printers">Przejdź do drukarek →</a></section>'
                if r["kind"]=="diagnostic":
                    content += '<section class="panel"><h2>Klucz diagnostyczny</h2><p>Tylko odczyt; nie ma użyć resetu i nie jest zamówieniem klienta.</p>'
                    if r["active"]:
                        content += form_start(csrf,"revoke",license_id=license_id)+'<label class="check"><input type="checkbox" name="confirm" value="yes" required> Zablokuj kolejne odczyty.</label><button class="danger">Dezaktywuj</button></form>'
                    content += f'<p><a href="/diagnostics?q={e(license_id)}">Raporty diagnostyczne tej licencji →</a></p></section>'
                if r["active"] and not r["return_state"] and not r["pilot_license"] and r["kind"]!="diagnostic":
                    content += f'<div class="two"><section class="panel"><h2>Doładuj licencję</h2>{form_start(csrf,"topup",license_id=license_id)}<label>Dodatkowe użycia<input type="number" name="credits" min="1" max="100000" value="1" required></label><button class="primary">Dodaj użycia</button></form></section><section class="panel"><h2>Dezaktywuj licencję</h2>{form_start(csrf,"revoke",license_id=license_id)}<label class="check"><input type="checkbox" name="confirm" value="yes" required> Blokuj dalsze korzystanie z kodu. Istniejące rezerwacje pozostają do rozliczenia.</label><button class="danger">Dezaktywuj</button></form></section></div>'
                content += '<section class="panel"><h2>Ostatnie operacje tej licencji</h2>'+table(OP_HEAD,op_rows(ops,csrf),"Nie wykonano operacji.")+'</section>'
                content += '<section class="panel"><h2>Historia zmian salda (ostatnie 100 wpisów)</h2>'+table(["Data","Zmiana salda","Powód","Operacja"],[[date(x["created"]),e(f'{x["delta"]:+d}'),e(x["reason"]),e(x["operation_id"] or "—")] for x in ledger],"Brak zmian.")+'</section>'
    return layout("Panel administratora",page,content,csrf)


PRINTER_LABELS = {"added":"Dodana","pilot":"Testowana","verified":"Przetestowana"}
PILOT_LABELS = {"active":"W toku","verified":"Zweryfikowany","cancelled":"Anulowany","inconclusive":"Bez pełnej weryfikacji"}


def printer_actions(row, csrf):
    model = row["model"]
    def confirm(action, label, description, cls):
        return (f'<details><summary>{e(label)}</summary>{form_start(csrf,action,model=model)}'
                f'<label class="check"><input type="checkbox" name="confirm" value="yes" required>{e(description)}</label>'
                f'<button class="{cls}">{e(label)}</button></form></details>')
    if row["pilot"]:
        pilot = row["pilot"]
        return (f'<small class="under">Test: {e(pilot["serial"])} · firmware: {e(pilot["firmware"] or "nieodczytany")}</small>'
                + license_link(pilot["license_id"],"Licencja testowa")
                + confirm("printer_cancel","Anuluj test","Blokuj nowe resety tym kodem. Wcześniej wydanych poleceń nie można cofnąć.","danger"))
    if row["public_enabled"]:
        return confirm("printer_disable","Wstrzymaj obsługę","Blokuj nowe resety klientów tego modelu.","danger")
    result = ""
    if row["verified_current"]:
        result += confirm("printer_enable","Dopuść do sprzedaży","Sprawdziłem wynik fizycznego testu. Dopuszczam wyłącznie zweryfikowany profil i zakres firmware.","primary")
    if row["current_profile"]:
        result += (f'<details><summary>Rozpocznij test</summary>{form_start(csrf,"printer_pilot",model=model)}'
                   '<label>Dokładny numer seryjny z programu<input name="serial" maxlength="128" required></label>'
                   '<label>Firmware (puste, jeśli nieodczytany)<input name="firmware" maxlength="128"></label>'
                   '<label class="check"><input type="checkbox" name="confirm" value="yes" required>'
                   'Testuję fizyczną drukarkę z wymienionym lub obsłużonym absorberem. Kod nie jest przeznaczony do sprzedaży.</label>'
                   '<button class="primary">Wystaw kod testu</button></form></details>')
    return result or "—"


def printer_page(service, db, csrf, query, prefix):
    rows, evidence, pilots = service.catalog.view(db)
    counts = {status:sum(r["status"]==status for r in rows) for status in PRINTER_LABELS}
    content = heading("Drukarki","Katalog zgodności, testy fizyczne i dostęp dla klientów.")+prefix
    content += '<div class="stats">'+''.join(stat(label,counts[key]) for key,label in PRINTER_LABELS.items())+'</div>'
    candidates = []
    repository = service.catalog.repository
    if hasattr(repository,"list_models"):
        registered={r["model"] for r in rows}
        candidates=[m for m,status in repository.list_models() if status=="candidate" and m not in registered]
    choices='<datalist id="candidate-printers">'+''.join(f'<option value="{e(m)}"></option>' for m in candidates)+'</datalist>'
    content += (f'<section class="panel"><h2>Dodaj model</h2>{form_start(csrf,"printer_add")}'
                '<div class="form-grid"><label>Model Epson<input name="model" list="candidate-printers" placeholder="np. L3150" maxlength="64" required></label>'+choices+
                '<label>Notatka (opcjonalna)<input name="note" maxlength="500" placeholder="np. egzemplarz do testów"></label></div>'
                '<div class="form-footer"><small>Dodanie modelu nie utworzy mapy resetu i nie udostępni go klientom.</small>'
                '<button class="primary">Dodaj drukarkę</button></div></form></section>')
    q,state = query.get("q","")[:128].lower(),query.get("state","")
    matched = [r for r in rows if q in (r["model"]+" "+r["note"]).lower()
               and (state not in PRINTER_LABELS or r["status"]==state)]
    p=page_number(query)
    rendered=[]
    for r in matched[(p-1)*PAGE_SIZE:p*PAGE_SIZE]:
        verified = ("Test laboratoryjny L3160 (zapis i restart)" if r["verification_source"]=="legacy_lab"
                    else date(r["verified_at"]))
        if r["verification_source"]=="pilot":
            verified += " · firmware: " + (r["verified_firmware"] or "nieodczytany")
        profile = e(r["profile_info"])
        if r["current_profile"]:
            profile += f'<small class="under mono" title="{e(r["current_profile"])}">{e(r["current_profile"][:12])}</small>'
        access = badge("verified","Dopuszczona") if r["public_current"] else badge("added","Zablokowana")
        rendered.append([e("Epson "+r["model"])+f'<small class="under">{e(r["note"])}</small><small class="under">Dodano: {date(r["created"])}</small>',
                         badge(r["status"],PRINTER_LABELS[r["status"]]),profile,access,
                         e(verified)+f'<small class="under">Potwierdzone resety LIVE: {r["successes"]}</small>',
                         printer_actions(r,csrf)])
    content += ('<section class="panel"><h2>Dodane modele</h2>'+
                filters("/printers",query,[("state","Status",[("","Wszystkie"),*PRINTER_LABELS.items()])],"Model lub notatka")+
                table(["Model","Status","Profil","Dostęp dla klientów","Weryfikacja","Działania"],rendered,"Brak pasujących modeli.")+
                pagination("/printers",query,p,len(matched)>p*PAGE_SIZE)+'</section>')
    content += ('<section class="panel"><h2>Historia potwierdzonych resetów (ostatnie 50)</h2>'+
                table(["Model","Numer seryjny","Firmware","Data","Źródło","Operacja"],
                      [[e(r["model"]),e(r["identity"]["serial"]),e(r["identity"]["firmware"] or "nieodczytany"),
                        date(r["created"]),e("Test fizyczny" if r["source"]=="pilot" else "LIVE"),
                        f'<a href="/operations?q={e(r["operation_id"])}">{e(r["operation_id"][:12])}</a>']
                       for r in evidence],"Brak pełnych weryfikacji z API.")+'</section>')
    content += ('<section class="panel"><h2>Historia testów fizycznych (ostatnie 50)</h2>'+
                table(["Model","Numer seryjny","Firmware","Status","Rozpoczęto","Zakończono"],
                      [[e(r["model"]),e(r["serial"]),e(r["firmware"] or "nieodczytany"),
                        badge(r["state"],PILOT_LABELS[r["state"]]),date(r["created"]),date(r["completed"])]
                       for r in pilots],"Nie rozpoczęto testów fizycznych.")+'</section>')
    return content

DIAGNOSTIC_STAGES = {"discovery":"Wyszukiwanie","transport_open":"Otwarcie połączenia",
                     "identify":"Identyfikacja","prepare":"Pobranie presetu","plan":"Weryfikacja presetu",
                     "eeprom_read":"Odczyt EEPROM","status":"Odczyt ST2","identity_recheck":"Ponowna identyfikacja",
                     "report":"Weryfikacja na serwerze","result":"Wynik","transport_close":"Zamknięcie połączenia"}
DIAGNOSTIC_REASONS = {"no_device":"Nie znaleziono drukarki","api_error":"Serwer odrzucił żądanie",
                      "network_error":"Brak połączenia z API","transport_error":"Błąd połączenia z urządzeniem",
                      "diagnostic_error":"Błąd diagnostyki","profile_not_tested":"Profil nieprzetestowany",
                      "reset_unavailable":"Reset niedostępny","printer_error":"Błąd zgłoszony przez drukarkę",
                      "serial_mismatch":"Niezgodny numer seryjny","invalid_st2":"Nieprawidłowy ST2","preset_rejected":"Preset odrzucony lub brak presetu",
                      "usbprint_probe":"Próba USBPRINT", "usbprint_read":"Odczyt USBPRINT potwierdzony"}

def diagnostic_row(row):
    body=json.loads(row["payload"])
    device=body.get("device") or {}
    identity=e(device["model"])+'<br><small>'+e(device["serial"])+'</small>' if device else "Nie rozpoznano"
    stage=DIAGNOSTIC_STAGES.get(body["stage"],body["stage"])
    reason=DIAGNOSTIC_REASONS.get(body["reason"],body["reason"])
    if body["http_status"] is not None:
        reason+=f' (HTTP {body["http_status"]})'
    events=body.get("usbprint_events",[])
    if events:
        stage += " · USBPRINT"
        last=next((event for event in reversed(events) if event["result"]=="error"),events[-1])
        reason += " · "+last["stage"]+" / "+last["result"]
    count=len(body["responses"])
    summary=f'{count} odpowiedzi' if count else "Brak odpowiedzi do zapisu"
    if events:
        summary += f" · {len(events)} etapów USBPRINT"
    if body.get("usbprint_frames"):
        summary += f" · {len(body['usbprint_frames'])} ramek D4"
    details=f'<details><summary>{e(summary)}</summary><pre class="diagnostic-raw">{e(json.dumps(body,ensure_ascii=False,indent=2))}</pre></details>'
    return [date(row["created"]),license_link(row["license_id"]),identity,
            e({"snmp":"Wi-Fi","usb":"USB","auto":"Automatyczne"}.get(body["transport"],body["transport"])),
            e(stage)+'<br><small>'+e(reason)+'</small>',details]
