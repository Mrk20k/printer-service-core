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
    style = {"held":"amber","settled":"green","released":"blue","live":"blue","sandbox":"gray","active":"green","revoked":"gray"}.get(value,"gray")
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
        nav = [("overview","/","Przegląd"),("licenses","/licenses","Licencje"),("operations","/operations","Operacje"),("complaints","/complaints","Reklamacje")]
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


def issued_card(issued):
    if not issued:
        return ""
    return f'''<section class="panel issued"><h2>Kod gotowy do wysłania</h2><p>Skopiuj i przekaż klientowi. Po opuszczeniu tej strony nie będzie można odczytać tego kodu z bazy.</p>
    <div class="copy-row"><input readonly id="new-key" value="{e(issued["key"])}" aria-label="Nowy kod licencji"><button type="button" class="primary" id="copy-key">Kopiuj kod</button></div>
    <p class="muted">Użycia: {e(issued["credits"])} · {e(issued["kind"])} · Zamówienie: {e(issued["order_ref"])}</p>{license_link(issued["license_id"],"Pokaż szczegóły licencji")}</section>'''


LICENSE_SQL = """SELECT l.id,l.kind,l.credits,l.active,l.label,l.created,ord.reference AS order_ref,
 (SELECT count(*) FROM operations o JOIN reservations r ON r.operation_id=o.id WHERE o.license_id=l.id AND r.state='held') AS reserved,
 (SELECT count(*) FROM operations o JOIN reservations r ON r.operation_id=o.id WHERE o.license_id=l.id AND r.state='settled') AS spent
 FROM licenses l LEFT JOIN orders ord ON ord.license_id=l.id"""
OP_SQL = """SELECT o.id,o.license_id,o.mode,o.identity,o.state,o.created,o.issued_expires,o.verified_count,o.changed_count,
 r.state AS billing_state,r.reason AS billing_reason,r.verification,r.updated,ord.reference AS order_ref
 FROM operations o LEFT JOIN reservations r ON r.operation_id=o.id LEFT JOIN orders ord ON ord.license_id=o.license_id"""


def license_rows(rows):
    return [[license_link(r["id"],r["order_ref"] or r["label"] or r["id"][:12])+
             f'<small class="under mono">{e(r["id"][:12])}</small>',
             badge(r["kind"],"LIVE" if r["kind"]=="live" else "Sandbox"),
             badge("active" if r["active"] else "revoked","Aktywna" if r["active"] else "Nieaktywna"),
             str(r["credits"]),str(r["reserved"]),str(r["spent"]),date(r["created"])] for r in rows]


LICENSE_HEAD = ["Licencja / zamówienie","Typ","Status","Dostępne","Rezerwacje","Zużyte","Utworzono"]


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
        row = [operation,license_link(r["license_id"],r["order_ref"]),device,badge(r["mode"],r["mode"]),e(state)+verification,billing]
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
            content += '<div class="stats">'+stat("Wystawione licencje",sums["n"],"LIVE i sandbox")+stat("Dostępne użycia",sums["available"],"Aktywne licencje")+stat("Rozliczone użycia",counts.get("settled",0),"LIVE i sandbox")+stat("Rezerwacje",counts.get("held",0),"W tym oczekujące na weryfikację")+'</div>'
            content += '<section class="panel"><div class="section-head"><h2>Ostatnie operacje</h2><a href="/operations">Wszystkie operacje →</a></div>'+table(OP_HEAD,op_rows(recent,csrf),"Brak operacji.")+'</section>'
        elif page == "licenses":
            p = page_number(query)
            q,kind,state = query.get("q","")[:128].lower(),query.get("kind",""),query.get("state","")
            where = ["instr(lower(l.id||' '||l.label||' '||coalesce(ord.reference,'')),?)>0 OR ?=''"]
            params = [q,q]
            if kind in ("live","sandbox"):
                where.append("l.kind=?"); params.append(kind)
            if state in ("active","revoked"):
                where.append("l.active=?"); params.append(int(state=="active"))
            rows = db.execute(LICENSE_SQL+" WHERE "+" AND ".join("("+x+")" for x in where)+" ORDER BY l.created DESC,l.id LIMIT ? OFFSET ?", (*params,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
            content = heading("Licencje","Wystawiaj kody i kontroluj saldo klientów.")+prefix+issue_form(csrf)
            content += '<section class="panel"><h2>Wystawione licencje</h2>'+filters("/licenses",query,[("kind","Typ",[("","Wszystkie"),("live","LIVE"),("sandbox","Sandbox")]),("state","Status",[("","Wszystkie"),("active","Aktywna"),("revoked","Nieaktywna")])],"Zamówienie, etykieta lub ID")+table(LICENSE_HEAD,license_rows(rows[:PAGE_SIZE]),"Brak pasujących licencji.")+pagination("/licenses",query,p,len(rows)>PAGE_SIZE)+'</section>'
        elif page in ("operations","complaints"):
            p = page_number(query)
            q,kind,state = query.get("q","")[:128].lower(),query.get("kind",""),query.get("state","")
            where=["(instr(lower(o.id||' '||o.license_id||' '||o.identity||' '||coalesce(ord.reference,'')),?)>0 OR ?='')"]; params=[q,q]
            if kind in ("live","sandbox"):
                where.append("o.mode=?"); params.append(kind)
            if page=="complaints":
                where.append("r.state='held' AND r.legacy=0")
            elif state in ("held","settled","released","none"):
                where.append("coalesce(r.state,'none')=?"); params.append(state)
            rows = db.execute(OP_SQL+" WHERE "+" AND ".join(where)+" ORDER BY o.created DESC,o.id LIMIT ? OFFSET ?",(*params,PAGE_SIZE+1,(p-1)*PAGE_SIZE)).fetchall()
            complaints = page=="complaints"
            content = heading("Reklamacje" if complaints else "Operacje","Oczekujące rezerwacje. Zwrot dopiero po sprawdzeniu wyniku." if complaints else "Historia prób resetowania i stan rozliczeń.")+prefix
            opts = [("kind","Tryb",[("","Wszystkie"),("live","LIVE"),("sandbox","Sandbox")])]
            if not complaints:
                opts.append(("state","Rozliczenie",[("","Wszystkie"),("held","Zarezerwowane"),("settled","Rozliczone"),("released","Zwrócone"),("none","Bez obciążenia")]))
            content += '<section class="panel">'+filters("/"+page,query,opts,"Drukarka, numer seryjny, zamówienie lub ID")+table(OP_HEAD+(["Decyzja"] if complaints else []),op_rows(rows[:PAGE_SIZE],csrf,complaints),"Brak pasujących operacji.")+pagination("/"+page,query,p,len(rows)>PAGE_SIZE)+'</section>'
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
                content += '<div class="stats">'+stat("Dostępne",r["credits"])+stat("Zarezerwowane",r["reserved"])+stat("Zużyte",r["spent"])+stat("Status","Aktywna" if r["active"] else "Nieaktywna",r["kind"])+'</div>'
                if r["active"]:
                    content += f'<div class="two"><section class="panel"><h2>Doładuj licencję</h2>{form_start(csrf,"topup",license_id=license_id)}<label>Dodatkowe użycia<input type="number" name="credits" min="1" max="100000" value="1" required></label><button class="primary">Dodaj użycia</button></form></section><section class="panel"><h2>Dezaktywuj licencję</h2>{form_start(csrf,"revoke",license_id=license_id)}<label class="check"><input type="checkbox" name="confirm" value="yes" required> Blokuj dalsze korzystanie z kodu. Istniejące rezerwacje pozostają do rozliczenia.</label><button class="danger">Dezaktywuj</button></form></section></div>'
                content += '<section class="panel"><h2>Ostatnie operacje tej licencji</h2>'+table(OP_HEAD,op_rows(ops,csrf),"Nie wykonano operacji.")+'</section>'
                content += '<section class="panel"><h2>Historia zmian salda (ostatnie 100 wpisów)</h2>'+table(["Data","Zmiana salda","Powód","Operacja"],[[date(x["created"]),e(f'{x["delta"]:+d}'),e(x["reason"]),e(x["operation_id"] or "—")] for x in ledger],"Brak zmian.")+'</section>'
    return layout("Panel administratora",page,content,csrf)
