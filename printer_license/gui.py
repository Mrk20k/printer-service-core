# SPDX-License-Identifier: AGPL-3.0-or-later
"""Desktop client for the v2 license API (Windows and Linux, Tk/ttk)."""
from argparse import ArgumentParser
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .desktop import DesktopController, Settings

TITLE = "Printer Service"
WARNING = ("Reset licznika NIE usuwa zużytego tuszu z drukarki.\n\n"
           "Przed resetem fizycznie wymień absorber (pampers). Reset bez wymiany "
           "może spowodować wyciek tuszu i uszkodzenie drukarki.\n\n"
           "Czy absorber został faktycznie wymieniony i chcesz wykonać zapis?")
BILLING = {"held": "Zarezerwowany", "settled": "Rozliczony", "released": "Zwolniony",
           "none": "Bez opłaty", "unknown": "Niepotwierdzony"}
BG, NAVY, INK, MUTED, ACCENT = "#edf2f6", "#18324b", "#182d40", "#526779", "#087a78"


class App:
    def __init__(self, root, controller, server):
        self.root, self.controller = root, controller
        self.preview = None
        self.busy = False
        self.events = queue.Queue()
        self.controls = []
        self.root.title(TITLE)
        self.root.geometry("840x760")
        self.root.minsize(720, 690)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.server = tk.StringVar(value=server)
        self.key = tk.StringVar()
        self.transport = tk.StringVar(value="Symulator (test)")
        self.ip = tk.StringVar()
        self.ca = tk.StringVar()
        self.http = tk.BooleanVar(value=False)
        self.replaced = tk.BooleanVar(value=False)
        self.op = tk.StringVar()
        self.device = tk.StringVar(value="Nie odczytano drukarki.")
        self.result = tk.StringVar(value="Wprowadź klucz i sprawdź saldo lub odczytaj plan.")
        self.counts = {k: tk.StringVar(value="—") for k in
                       ("credits_remaining", "reserved_credits", "spent_credits")}
        self._style()
        self._build()
        for var in (self.server, self.key, self.transport, self.ip, self.ca, self.http):
            var.trace_add("write", self.invalidate)
        self.replaced.trace_add("write", lambda *_: self.sync())
        self.op.trace_add("write", lambda *_: self.sync())
        self.sync()
        root.after(100, self.poll)

    def _style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", font=("Segoe UI", 10), foreground=INK)
        s.configure("TFrame", background=BG)
        s.configure("Panel.TFrame", background="white")
        s.configure("TLabel", background=BG)
        s.configure("Panel.TLabel", background="white")
        s.configure("Heading.TLabel", background="white", font=("Segoe UI", 12, "bold"))
        s.configure("Count.TLabel", background="white", font=("Segoe UI", 23, "bold"),
                    foreground=NAVY)
        s.configure("TCheckbutton", background="white")
        s.configure("TButton", padding=(10, 7))
        s.configure("Primary.TButton", background=ACCENT, foreground="white",
                    font=("Segoe UI", 10, "bold"))
        s.map("Primary.TButton", background=[("disabled", "#a9b8bf"), ("active", "#066563")])
        s.configure("Treeview", rowheight=23, background="white", fieldbackground="white")
        s.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _panel(self, parent, title):
        p = ttk.Frame(parent, padding=(14, 10), style="Panel.TFrame")
        p.pack(fill="x", pady=(0, 8))
        ttk.Label(p, text=title, style="Heading.TLabel").pack(anchor="w", pady=(0, 7))
        return p

    def _entry(self, parent, row, label, var, *, show=None, label_col=0, col=1):
        ttk.Label(parent, text=label, style="Panel.TLabel").grid(row=row, column=label_col, sticky="w", padx=(0, 8), pady=3)
        e = ttk.Entry(parent, textvariable=var, show=show or "")
        e.grid(row=row, column=col, sticky="ew", pady=3, padx=(0, 8))
        self.controls.append(e)
        return e

    def _build(self):
        head = tk.Frame(self.root, bg=NAVY, padx=22, pady=14)
        head.pack(fill="x")
        tk.Label(head, text=TITLE, bg=NAVY, fg="white", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(head, text="Epson L3160  •  Reset licznika zużytego tuszu",
                 bg=NAVY, fg="#cbdce8", font=("Segoe UI", 10)).pack(anchor="w")
        body = ttk.Frame(self.root, padding=(16, 10))
        body.pack(fill="both", expand=True)
        p = self._panel(body, "Połączenie")
        f = ttk.Frame(p, style="Panel.TFrame")
        f.pack(fill="x")
        f.columnconfigure(1, weight=1)
        f.columnconfigure(3, weight=1)
        self._entry(f, 0, "Serwer", self.server)
        self._entry(f, 0, "Klucz licencyjny", self.key, show="•", label_col=2, col=3)
        ttk.Label(f, text="Tryb", style="Panel.TLabel").grid(row=1, column=0, sticky="w")
        self.mode_box = ttk.Combobox(f, textvariable=self.transport, state="readonly",
                                    values=("Symulator (test)", "Drukarka Wi-Fi (SNMP)"))
        self.mode_box.grid(row=1, column=1, sticky="ew", padx=(0,8), pady=3)
        self.ip_entry = self._entry(f, 1, "IP drukarki", self.ip, label_col=2, col=3)
        self.http_check = ttk.Checkbutton(f, text="Zezwól na HTTP w LAN tylko dla sandbox", variable=self.http)
        self.http_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=3)
        self.controls.append(self.http_check)
        ttk.Label(f, text="Certyfikat CA", style="Panel.TLabel").grid(row=2, column=2, sticky="w")
        cert = ttk.Frame(f, style="Panel.TFrame")
        cert.grid(row=2, column=3, sticky="ew")
        ca_entry = ttk.Entry(cert, textvariable=self.ca)
        ca_entry.pack(side="left", fill="x", expand=True)
        browse = ttk.Button(cert, text="…", width=3, command=self.choose_ca)
        browse.pack(side="left")
        self.controls.extend((ca_entry, browse))

        balance = ttk.Frame(body)
        balance.pack(fill="x", pady=(0,8))
        for label, key in (("Dostępne", "credits_remaining"), ("Zarezerwowane", "reserved_credits"),
                           ("Zużyte", "spent_credits")):
            c = ttk.Frame(balance, padding=(14, 6), style="Panel.TFrame")
            c.pack(side="left", fill="x", expand=True, padx=(0, 6))
            ttk.Label(c, text=label, style="Panel.TLabel").pack(anchor="w")
            ttk.Label(c, textvariable=self.counts[key], style="Count.TLabel").pack(anchor="w")
        self.balance_button = ttk.Button(balance, text="Sprawdź saldo", command=self.balance)
        self.balance_button.pack(side="right", padx=(4,0))

        plan = self._panel(body, "Drukarka i podgląd zapisu")
        ttk.Label(plan, textvariable=self.device, style="Panel.TLabel", wraplength=680).pack(anchor="w")
        table = ttk.Frame(plan, style="Panel.TFrame")
        table.pack(fill="x", pady=6)
        self.tree = ttk.Treeview(table, columns=("addr", "before", "after"), show="headings", height=3)
        for col, label in (("addr","Adres pamięci"), ("before","Przed"), ("after","Po resecie")):
            self.tree.heading(col, text=label)
            self.tree.column(col, anchor="center", width=125)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="x", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("changed", foreground=ACCENT)
        self.notice = tk.Label(plan, text="Symulator: nie łączy się z fizyczną drukarką.",
                               bg="#e8f4f3", fg="#175b59", anchor="w", justify="left",
                               padx=10, pady=6, wraplength=660)
        self.notice.pack(fill="x", pady=(2,4))
        self.replace_check = ttk.Checkbutton(plan, text="Potwierdzam, że absorber został fizycznie wymieniony.",
                                              variable=self.replaced)
        self.replace_check.pack(anchor="w", pady=2)
        actions = ttk.Frame(plan, style="Panel.TFrame")
        actions.pack(fill="x")
        self.preview_button = ttk.Button(actions, text="Odczytaj plan (bez zapisu)", command=self.read_plan)
        self.preview_button.pack(side="left")
        self.reset_button = ttk.Button(actions, text="Wykonaj reset", style="Primary.TButton", command=self.reset)
        self.reset_button.pack(side="right")

        p = self._panel(body, "Wynik i rozliczenie")
        r = ttk.Frame(p, style="Panel.TFrame")
        r.pack(fill="x")
        r.columnconfigure(1, weight=1)
        self.op_entry = self._entry(r, 0, "ID operacji", self.op)
        self.lookup_button = ttk.Button(r, text="Sprawdź", command=self.lookup)
        self.lookup_button.grid(row=0, column=2, padx=(0,6))
        self.confirm_button = ttk.Button(r, text="Potwierdź restart", command=self.confirm)
        self.confirm_button.grid(row=0, column=3)
        ttk.Label(p, textvariable=self.result, style="Panel.TLabel", wraplength=690,
                  justify="left").pack(anchor="w", pady=(5,0))
        self.progress = ttk.Progressbar(body, mode="indeterminate")
        self.progress.pack(fill="x")

    def choose_ca(self):
        name = filedialog.askopenfilename(parent=self.root, title="Wybierz zaufany certyfikat CA",
                                          filetypes=[("Certyfikaty", "*.pem *.crt *.cer"), ("Wszystkie", "*")])
        if name:
            self.ca.set(name)

    def settings(self):
        return Settings(self.server.get().strip(), self.key.get().strip(),
                        "sim" if self.transport.get().startswith("Symulator") else "snmp",
                        self.ip.get().strip(), self.http.get(), self.ca.get().strip())

    def clear_plan(self):
        self.preview = None
        self.replaced.set(False)
        if hasattr(self, "tree"):
            self.tree.delete(*self.tree.get_children())
        self.device.set("Nie odczytano drukarki.")

    def invalidate(self, *_):
        self.clear_plan()
        for v in self.counts.values():
            v.set("—")
        self.sync()

    def sync(self):
        real = self.transport.get().startswith("Drukarka")
        for w in self.controls:
            w.configure(state="disabled" if self.busy else "normal")
        self.mode_box.configure(state="disabled" if self.busy else "readonly")
        self.ip_entry.configure(state="normal" if real and not self.busy else "disabled")
        self.http_check.configure(state="normal" if not real and not self.busy else "disabled")
        self.replace_check.configure(state="normal" if real and self.preview and not self.busy else "disabled")
        self.notice.configure(
            text=("UWAGA: przed resetem fizycznie wymień absorber. Reset nie usuwa tuszu."
                  if real else "Symulator: każdy nowy test zaczyna się od sztucznego stanu drukarki."),
            bg="#fff1d2" if real else "#e8f4f3", fg="#854700" if real else "#175b59")
        for w in (self.balance_button, self.preview_button):
            w.configure(state="disabled" if self.busy else "normal")
        ready = bool(self.preview and self.preview.changed_count and self.preview.credits_remaining
                     and (not real or self.replaced.get()))
        self.reset_button.configure(state="normal" if ready and not self.busy else "disabled")
        self.reset_button.configure(text="Wykonaj reset" if real else "Wykonaj test resetu")
        self.lookup_button.configure(state="normal" if self.op.get().strip() and not self.busy else "disabled")
        self.confirm_button.configure(state="normal" if real and self.op.get().strip() and not self.busy else "disabled")

    def start(self, action, fn, done, settings):
        if self.busy:
            return
        self.busy = True
        self.result.set(action + "…")
        self.sync()
        self.progress.start(12)

        def run():
            try:
                result = fn()
                self.events.put(("done", done, result))
            except Exception as exc:
                err = str(exc) or type(exc).__name__
                if settings.key:
                    err = err.replace(settings.key, "[klucz ukryty]")
                self.events.put(("error", err))
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "op":
                self.op.set(event[1])
                continue
            self.busy = False
            self.progress.stop()
            if event[0] == "done":
                event[1](event[2])
            else:
                self.result.set("Błąd: " + event[1])
                # A failed write is never silently retried.
            self.sync()
        self.root.after(100, self.poll)

    def update_counts(self, data):
        for k, v in self.counts.items():
            value = data.get(k)
            v.set(str(value) if type(value) is int else "—")

    def balance(self):
        s = self.settings()
        def done(data):
            self.update_counts(data)
            self.result.set("Połączenie z serwerem działa. Typ klucza: " + str(data.get("kind", "—")))
        self.start("Sprawdzanie salda", lambda: self.controller.balance(s), done, s)

    def read_plan(self):
        self.clear_plan()
        s = self.settings()
        def done(preview):
            self.preview = preview
            self.counts["credits_remaining"].set(str(preview.credits_remaining))
            self.device.set(f'{preview.device["model"]}   |   S/N: {preview.device["serial"]}   |   Zmiany: {preview.changed_count}')
            for a, b, c in preview.changes:
                self.tree.insert("", "end", values=(a, b, c), tags=("changed",) if b != c else ())
            self.result.set("Podgląd: nie wykonano zapisu ani nie zarezerwowano kredytu."
                            if preview.changed_count else "Licznik nie wymaga zmian. Nie pobrano kredytu.")
        self.start("Odczytywanie planu", lambda: self.controller.preview(s), done, s)

    def reset(self):
        s, preview = self.settings(), self.preview
        if not preview or not preview.changed_count:
            return
        real = s.transport != "sim"
        if real and not self.replaced.get():
            return
        prompt = WARNING if real else "Wykonać reset symulatora? Nie zmieni fizycznej drukarki. Udany test zużyje jeden kredyt sandbox."
        if real:
            prompt += f'\n\nDrukarka: {preview.device["model"]}\nS/N: {preview.device["serial"]}'
        if not messagebox.askyesno(TITLE, prompt, default="no", icon="warning" if real else "question", parent=self.root):
            self.result.set("Anulowano. Nie wykonano zapisu.")
            return
        replaced = self.replaced.get() if real else False
        self.clear_plan()
        def work():
            result = self.controller.apply(s, preview, physically_replaced=replaced,
                                           confirmed=True, on_operation=lambda op: self.events.put(("op", op)))
            return self.with_balance(s, result)
        self.start("Wykonywanie resetu — nie wyłączaj drukarki", work, self.show_result, s)

    def with_balance(self, settings, result):
        try:
            balance = self.controller.balance(settings)
        except Exception:
            balance = {}
        return result, balance

    def show_result(self, payload):
        data, balance = payload
        self.update_counts(balance)
        self.op.set(data.get("operation_id", self.op.get()))
        billing = "Rozliczenie: " + BILLING.get(data.get("billing_state"), "Niepotwierdzone")
        if data.get("post_restart_verified") is True:
            message = "Weryfikacja po restarcie zakończona pomyślnie."
        elif data.get("post_restart_verified") is False:
            message = "Weryfikacja po restarcie nie powiodła się. Sprawdź stan drukarki; nie ponawiaj zapisu."
        elif data.get("state") == "memory_verified":
            if data.get("restart_required") or data.get("billing_state") == "held":
                message = "Pamięć zweryfikowana. Uruchom drukarkę ponownie i kliknij Potwierdź restart."
            elif data.get("billing_state") == "settled" and self.settings().transport == "sim":
                message = "Test symulatora zakończony pomyślnie. Nie zmieniono fizycznej drukarki."
            elif data.get("billing_state") == "settled":
                message = "Zapis i rozliczenie potwierdzone. Nie dowodzi to usunięcia wcześniej istniejącej blokady."
            else:
                message = "Zapis zweryfikowany; nie jest to dowód usunięcia blokady drukarki."
        elif data.get("state") == "no_change":
            message = "Brak zmian, bez opłaty."
        elif data.get("state") in ("interrupted", "not_attempted", "issued"):
            message = "Operacja wymaga weryfikacji. Nie ponawiaj zapisu w ciemno."
        else:
            message = "Stan operacji: " + str(data.get("state", "nieznany"))
        if data.get("reported") is False:
            message += " Serwer nie potwierdził raportu. Sprawdź stan według ID."
        self.result.set(message + " " + billing + ".")

    def lookup(self):
        s, op = self.settings(), self.op.get().strip()
        self.start("Sprawdzanie operacji", lambda: self.with_balance(s, self.controller.operation(s, op)),
                   self.show_result, s)

    def confirm(self):
        s, op = self.settings(), self.op.get().strip()
        if not messagebox.askyesno(TITLE, "Czy drukarka została wyłączona, ponownie włączona i jest gotowa do odczytu?\n"
                                   "Sprawdzenie nie zapisuje pamięci ani nie rezerwuje nowego kredytu.",
                                   parent=self.root, default="no"):
            return
        self.start("Weryfikacja po restarcie", lambda: self.with_balance(
            s, self.controller.confirm(s, op, restart_confirmed=True)), self.show_result, s)

    def close(self):
        if self.busy:
            messagebox.showwarning(TITLE, "Poczekaj na zakończenie operacji.", parent=self.root)
        else:
            self.root.destroy()


def main(argv=None):
    parser = ArgumentParser(description="Printer Service — aplikacja okienkowa")
    parser.add_argument("--server", default="http://127.0.0.1:8080")
    parser.add_argument("--journal-dir", default="journals")
    args = parser.parse_args(argv)
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        parser.exit(1, f"Nie można otworzyć okna Tk: {exc}\n")
    App(root, DesktopController(args.journal_dir), args.server)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
