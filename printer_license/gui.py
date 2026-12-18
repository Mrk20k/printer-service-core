# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal Qt desktop client for the v2 licensing API."""
from argparse import ArgumentParser
from dataclasses import replace
import os
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QLockFile, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton,
                               QVBoxLayout, QWidget)

from printer_core.models import ServiceError
from printer_core.profiles import normalize
from .common import ApiError
from .desktop import DesktopController, Settings
from .diagnostic_trace import Trace, delivery_note
from .discovery import Device, discover_usb, discover_wifi, preferred_device, scan_devices
from .pending import Pending, PendingStore

TITLE = "Printer Pampers Reset"


WARNING = ("UWAGA \n\n"
           "Resetowanie licznika absorbera powinno zostać poprzedzone fizyczną wymianą absorbera (pampersa). \n\n"
           
           "Twórca oprogramowania nie ponosi odpowiedzialności za skutki niewłaściwego użycia. \n\n")
STYLE = """
QWidget { background: #ffffff; color: #172c3a; font-size: 15px; }
QFrame#header { background: #a7deea; }
QLabel#brand { background: transparent; font-size: 24px; font-weight: 650; color: #183949; }
QLabel#label { font-weight: 600; }
QLabel#balance { color: #153c50; font-size: 18px; font-weight: 650; }
QLabel#status { color: #526575; font-size: 13px; }
QLabel#status[error="true"] { color: #ab3527; }
QLabel#footer { color: #71818c; font-size: 12px; }
QLineEdit, QComboBox { border: 1px solid #c9d6dd; border-radius: 6px;
                      background: #fff; padding: 8px 11px; min-height: 23px; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #168ba5; }
QLineEdit:disabled, QComboBox:disabled { background: #f5f7f8; color: #8998a1; }
QPushButton { background: #fff; border: 1px solid #c4d2da; border-radius: 6px;
              padding: 9px 16px; font-weight: 600; }
QPushButton:hover { background: #eef7fa; border-color: #75b1c0; }
QPushButton:disabled { color: #8d99a2; background: #f1f3f5; border-color: #dde4e8; }
QPushButton#primary { background: #176f87; color: white; border: none; padding: 12px 25px; }
QPushButton#primary:hover { background: #105a6e; }
QPushButton#primary:disabled { background: #e2e8eb; color: #8f9da5; }
QPushButton#help { border: 1px solid #aebfc8; border-radius: 10px; padding: 0;
                   color: #52717e; font-weight: 600; }
"""


class WorkerSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Worker(QRunnable):
    def __init__(self, job, key):
        super().__init__()
        self.job, self.key = job, key
        self.signals = WorkerSignals()

    def run(self):
        try:
            self.signals.done.emit(self.job())
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            self.signals.failed.emit(detail.replace(self.key, "[klucz ukryty]") if self.key else detail)


class Window(QWidget):
    def __init__(self, controller, pending_store, server, *, ca_file="", sandbox=False,
                 insecure_sandbox=False, extra_ip="", support=""):
        super().__init__()
        self.controller, self.store = controller, pending_store
        self.base = Settings(server, "", ca_file=ca_file, insecure_sandbox=insecure_sandbox)
        self.sandbox = sandbox or insecure_sandbox
        self.extra_ip = extra_ip
        self.settings = None
        self.license_id = None
        self.remaining = None
        self.diagnostic = False
        self.preview = None
        self.pending = None
        self.busy = False
        self.worker = None
        self.completed = None
        self.setWindowTitle(TITLE)
        self.setMinimumSize(475, 570)
        self.resize(550, 570)
        self.setStyleSheet(STYLE)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QFrame(objectName="header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(28, 17, 28, 17)
        hl.addWidget(QLabel(TITLE, objectName="brand"))
        layout.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(30, 26, 30, 19)
        body.setSpacing(12)
        layout.addLayout(body, 1)
        key_label = QHBoxLayout()
        key_label.setSpacing(7)
        key_label.addWidget(QLabel("Podaj klucz produktu", objectName="label"))
        help_button = QPushButton("?", objectName="help")
        help_button.setFixedSize(21, 21)
        help_button.setToolTip("Klucz produktu został wysłany na Twój adres e-mail po zakupie.")
        help_button.setAccessibleName("Gdzie znaleźć klucz produktu?")
        help_button.clicked.connect(lambda: QMessageBox.information(
            self, TITLE, "Klucz produktu został wysłany na Twój adres e-mail po zakupie."))
        key_label.addWidget(help_button)
        key_label.addStretch()
        body.addLayout(key_label)
        key_row = QHBoxLayout()
        self.key = QLineEdit()
        self.key.setPlaceholderText("Wklej klucz produktu")
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setAccessibleName("Klucz produktu")
        self.load_button = QPushButton("Wczytaj")
        key_row.addWidget(self.key, 1)
        key_row.addWidget(self.load_button)
        body.addLayout(key_row)
        self.balance = QLabel("Pozostałe użycia: —", objectName="balance")
        body.addWidget(self.balance)
        body.addSpacing(14)

        body.addWidget(QLabel("Typ połączenia", objectName="label"))
        self.mode = QComboBox()
        self.mode.setAccessibleName("Typ połączenia")
        self.mode.addItem("Wybierz połączenie", None)
        body.addWidget(self.mode)
        body.addSpacing(4)
        body.addWidget(QLabel("Drukarka", objectName="label"))
        printers = QHBoxLayout()
        self.printers = QComboBox()
        self.printers.setAccessibleName("Drukarki")
        self.printers.addItem("Wybierz drukarkę", None)
        self.refresh = QPushButton("Odśwież")
        printers.addWidget(self.printers, 1)
        printers.addWidget(self.refresh)
        body.addLayout(printers)

        self.status = QLabel("", objectName="status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(48)
        body.addWidget(self.status)
        body.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        self.reset = QPushButton("Zresetuj", objectName="primary")
        self.reset.setMinimumWidth(146)
        actions.addWidget(self.reset)
        body.addLayout(actions)
        body.addSpacing(9)
        footer = QLabel(
            f"W razie problemów napisz: {support}" if support else
            "W przypadku nieprawidłowego działania oprogramowania skontaktuj się ze sprzedawcą za pośrednictwem Allegro lub wyślij wiadomość na adres printerpampersreset@gmail.com", objectName="footer")
        footer.setTextFormat(Qt.TextFormat.PlainText)
        footer.setWordWrap(True)
        footer.setMinimumHeight(45)
        body.addWidget(footer)

        self.key.textChanged.connect(self.key_changed)
        self.key.returnPressed.connect(self.load_key)
        self.load_button.clicked.connect(self.load_key)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.printers.currentIndexChanged.connect(self.printer_changed)
        self.refresh.clicked.connect(self.scan)
        self.reset.clicked.connect(self.reset_clicked)
        self.sync()

    def status_text(self, message="", *, error=False):
        self.status.setText(message)
        self.status.setProperty("error", error)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def set_remaining(self, remaining):
        self.remaining = remaining if type(remaining) is int and remaining >= 0 else None
        self.balance.setText("Tryb diagnostyczny · bez resetu" if self.diagnostic else
                             f"Pozostałe użycia: {self.remaining if self.remaining is not None else '—'}")

    def selection(self):
        return self.printers.currentData()

    def selected_settings(self):
        device = self.selection()
        if not isinstance(device, Device) or not self.settings:
            return None
        return replace(self.settings, transport=device.transport, ip=device.ip,
                       usb_index=device.usb_index, usbprint_path=device.usbprint_path, model=normalize(device.identity.model))

    def sync(self):
        loaded = self.settings is not None
        mode = self.mode.currentData()
        device = self.selection()
        self.key.setEnabled(not self.busy)
        self.load_button.setEnabled(not self.busy and bool(self.key.text().strip()))
        self.mode.setEnabled(loaded and not self.busy)
        self.printers.setEnabled(loaded and self.printers.count() > 1 and not self.busy)
        self.refresh.setEnabled(loaded and mode is not None and not self.busy)
        if self.diagnostic:
            self.reset.setText("Sprawdź ponownie")
            ready = isinstance(device, Device) and device.identified
        elif self.pending:
            self.reset.setText("Sprawdź rozliczenie" if self.pending.transport == "sim" else "Sprawdź po restarcie")
            ready = self.pending.transport == "sim" or (
                isinstance(device, Device) and device.transport == self.pending.transport
                and device.identity.serial == self.pending.serial)
        else:
            self.reset.setText("Zresetuj")
            ready = (self.preview is not None and self.preview.settings == self.selected_settings()
                     and self.preview.changed_count > 0 and bool(self.remaining))
        self.reset.setEnabled(loaded and not self.busy and bool(ready))

    def clear_devices(self):
        self.printers.blockSignals(True)
        self.printers.clear()
        self.printers.addItem("Wybierz drukarkę", None)
        self.printers.blockSignals(False)
        self.preview = None

    @Slot()
    def key_changed(self):
        self.settings = self.license_id = self.pending = None
        self.diagnostic = False
        self.set_remaining(None)
        self.mode.blockSignals(True)
        self.mode.clear()
        self.mode.addItem("Wybierz połączenie", None)
        self.mode.blockSignals(False)
        self.clear_devices()
        self.status_text("Kod diagnostyczny: wyniki nieudanych testów, numer seryjny i odpowiedzi drukarki "
                         "będą wysłane do serwisu w celu analizy." if self.key.text().strip().startswith("PSC-D-") else "")
        self.sync()

    def start(self, message, job, completed):
        if self.busy:
            return
        self.busy = True
        self.completed = completed
        self.status_text(message)
        self.sync()
        self.worker = Worker(job, self.key.text().strip())
        self.worker.signals.done.connect(self.on_done, Qt.ConnectionType.QueuedConnection)
        self.worker.signals.failed.connect(self.on_failed, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(self.worker)

    @Slot(object)
    def on_done(self, data):
        done = self.completed
        self.completed = self.worker = None
        self.busy = False
        try:
            if done:
                done(data)
        except Exception as exc:
            self.on_failed(str(exc))
        self.sync()

    @Slot(str)
    def on_failed(self, error):
        self.worker = self.completed = None
        self.busy = False
        self.preview = None
        if self.license_id:
            try:
                self.pending = self.store.load(self.license_id)
            except Exception:
                pass
        key = self.key.text().strip()
        error = error.replace(key, "[klucz ukryty]") if key else error
        if self.pending:
            error += " Nie ponawiaj resetu — sprawdź stan operacji."
        self.status_text(error, error=True)
        self.sync()

    @Slot()
    def load_key(self):
        if self.busy or not self.key.text().strip():
            return
        self.key_changed()
        config = replace(self.base, key=self.key.text().strip())
        def job():
            balance = self.controller.balance(config)
            kind = balance.get("kind")
            if kind not in ("live", "sandbox", "diagnostic"):
                raise ServiceError("Nieznany typ klucza produktu.")
            if kind == "sandbox" and not self.sandbox:
                raise ServiceError("To klucz testowy. Uruchom aplikację w trybie testowym.")
            license_id = balance["license_id"]
            pending = None if kind == "diagnostic" else self.store.load(license_id)
            if pending:
                state = self.controller.operation(config, pending.operation_id)
                if state.get("billing_state") in ("settled", "released", "none"):
                    self.store.clear(license_id)
                    pending = None
            return balance, pending

        def done(data):
            balance, self.pending = data
            self.settings, self.license_id = config, balance["license_id"]
            self.diagnostic = balance["kind"] == "diagnostic"
            self.set_remaining(balance["credits_remaining"])
            self.mode.blockSignals(True)
            self.mode.clear()
            self.mode.addItem("Wybierz połączenie", None)
            if balance["kind"] == "sandbox":
                self.mode.addItem("Symulator (test)", "sim")
            else:
                self.mode.addItem("Automatyczne (USB / Wi-Fi)", "auto")
                self.mode.addItem("USB", "usb")
                self.mode.addItem("Wi-Fi", "snmp")
            self.mode.setCurrentIndex(1)
            self.mode.blockSignals(False)
            if not self.diagnostic and not self.remaining and not self.pending:
                self.status_text("Brak dostępnych użyć.")
            else:
                self.scan()
        self.start("Sprawdzanie klucza…", job, done)

    @Slot()
    def mode_changed(self):
        self.clear_devices()
        self.sync()
        if self.mode.currentData() and self.settings and not self.busy:
            self.scan()

    @Slot()
    def scan(self):
        if self.busy or not self.settings:
            return
        mode = self.mode.currentData()
        if not mode:
            return
        self.clear_devices()

        if not self.diagnostic and not self.remaining and not self.pending:
            self.status_text("Brak dostępnych użyć.")
            self.sync()
            return

        diagnostic=self.diagnostic
        settings=self.settings
        def job():
            trace=Trace(mode) if diagnostic else None
            try:
                result=scan_devices(mode,extra_ip=self.extra_ip,usb=discover_usb,wifi=discover_wifi,
                                    **({"trace":trace} if diagnostic else {}))
            except Exception as exc:
                if diagnostic:
                    delivery=self.controller.diagnostic_failure(settings,trace,exc)
                    raise ServiceError(str(exc)+delivery_note(delivery)) from exc
                raise
            delivery=None
            detected = bool(trace and any(event["pid"] is not None for event in trace.usbprint_events))
            d4_open = bool(trace and any(event["stage"]=="channel_open" and event["result"]=="ok"
                                         for event in trace.usbprint_events))
            if diagnostic and (not result.devices or detected):
                delivery=self.controller.diagnostic_failure(settings,trace,unavailable=result.unavailable,
                    **({"reason":"usbprint_probe"} if detected else {}))
            return result,delivery,detected,d4_open

        def done(data):
            result,delivery,detected,d4_open=data
            devices = result.devices
            selected = preferred_device(devices, pending=self.pending)
            self.printers.blockSignals(True)
            for device in devices:
                label = ("Epson L3160 (symulator)" if mode == "sim" else
                         f"{device.label} · {device.connection_label}")
                self.printers.addItem(label, device)
            if selected is not None:
                self.printers.setCurrentIndex(devices.index(selected) + 1)
            self.printers.blockSignals(False)
            if selected is not None:
                self.printer_changed()
            elif self.pending:
                self.status_text("Nie znaleziono drukarki poprzedniej operacji. Połącz ją przez ten sam "
                                 "typ połączenia i kliknij Odśwież. Nie ponawiaj resetu.", error=True)
            elif devices:
                self.status_text("Wykryto kilka drukarek. Wybierz właściwą z listy.")
            else:
                message = ("Nie znaleziono drukarki. Podłącz ją kablem USB lub upewnij się, że komputer "
                           "i drukarka są w tej samej sieci Wi-Fi. Następnie kliknij Odśwież.")
                if d4_open:
                    message = ("Wykryto drukarkę Epson i otwarto kanał serwisowy USB. "
                               "Nie udało się potwierdzić jej tożsamości lub statusu. "
                               "Zamknij inne narzędzia Epson i kliknij Odśwież.")
                elif detected:
                    message = ("Wykryto interfejs USBPRINT Epson, lecz nie potwierdzono sesji serwisowej D4. "
                               "Zamknij inne narzędzia Epson, sprawdź połączenie i kliknij Odśwież.")
                if result.unavailable:
                    message += " Nie udało się sprawdzić: " + ", ".join(result.unavailable) + "."
                if delivery:
                    message+=delivery_note(delivery)
                self.status_text(message, error=True)
        self.start("Wyszukiwanie drukarek…", job, done)

    @Slot()
    def printer_changed(self):
        self.preview = None
        device = self.selection()
        self.sync()
        if self.busy or not isinstance(device, Device):
            return
        if not device.identified:
            self.status_text("Nie udało się jednoznacznie rozpoznać drukarki.", error=True)
            return
        if self.pending:
            if device.transport == self.pending.transport and device.identity.serial == self.pending.serial:
                self.status_text("Wybrano drukarkę poprzedniej operacji. Sprawdź po restarcie.")
            else:
                self.status_text("Wybierz drukarkę poprzedniej operacji, aby sprawdzić wynik.", error=True)
            return
        settings = self.selected_settings()
        if self.diagnostic:
            def diagnostic_done(result):
                if not result["profile_tested"]:
                    message = "Odczyt prawidłowy. Profil istnieje, ale fizyczny reset nie został przetestowany."
                elif not result["reset_available"]:
                    message = "Odczyt prawidłowy. Profil przetestowany, lecz niedopuszczony obecnie do resetu."
                elif not result["changed_count"]:
                    message = "Odczyt prawidłowy. Wartości licznika są już zgodne z presetem."
                else:
                    message = "Odczyt prawidłowy. Profil resetu dostępny — wymagany osobny klucz LIVE."
                if result["printer_state"] != "idle" or result["error_code"]:
                    message += " Stan drukarki: " + result["printer_state"] + (", błąd " + result["error_code"] if result["error_code"] else "") + "."
                if result.get("diagnostic_delivery"):
                    message+=delivery_note(result["diagnostic_delivery"])
                if settings.usbprint_path:
                    message = "USBPRINT (test): " + message + " Reset przez ten transport jest wyłączony."
                self.status_text(message + " Nie zmieniono pamięci drukarki.")
            def diagnostic_job():
                return self.controller.diagnose(settings,expected_serial=device.identity.serial)
            self.start("Diagnostyka drukarki — tylko odczyt…",diagnostic_job,diagnostic_done)
            return
        def done(preview):
            self.preview = preview
            self.set_remaining(preview.credits_remaining)
            if not preview.changed_count:
                self.status_text("Drukarka jest dostępna. Licznik nie wymaga resetu.")
            elif not self.remaining:
                self.status_text("Drukarka jest dostępna, ale nie masz pozostałych użyć.", error=True)
            else:
                self.status_text("Drukarka jest dostępna i gotowa do resetu.")
        def job():
            try:
                return self.controller.preview(settings, expected_serial=device.identity.serial)
            except ApiError as exc:
                if exc.status == 400 and (str(exc).startswith("Model nie znajduje się")
                                          or str(exc).startswith("Profil wymaga dodatkowej")
                                          or str(exc).startswith("Brak jednoznacznego profilu")):
                    raise ServiceError(f"Wykryto Epson {settings.model}, ale serwer nie ma "
                                       "zweryfikowanego profilu resetowania. Skontaktuj się ze sprzedawcą.") from exc
                raise
        self.start("Sprawdzanie drukarki i pobieranie profilu z serwera…", job, done)

    def ask(self, title, text, accept, *, warning=False):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Question)
        box.setText(text)
        yes = box.addButton(accept, QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton("Anuluj", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        return box.clickedButton() is yes

    @Slot()
    def reset_clicked(self):
        if self.busy or not self.reset.isEnabled():
            return
        if self.diagnostic:
            self.printer_changed()
            return
        if self.pending:
            self.verify_pending()
            return
        config, preview = self.selected_settings(), self.preview
        real = config.transport != "sim"
        if real:
            accepted = self.ask("Wymiana absorbera", WARNING,
                                "Absorber wymieniony – zresetuj", warning=True)
        else:
            accepted = self.ask("Reset testowy", "Test nie zmieni fizycznej drukarki. Zużyje jedno użycie testowe.",
                                "Zresetuj symulator")
        if not accepted:
            self.status_text("Anulowano. Nie zużyto użycia.")
            return
        license_id = self.license_id
        self.preview = None

        def job():
            def record(op):
                self.store.save(license_id, Pending(op, config.transport, preview.device["serial"]))
            result = self.controller.apply(config, preview, physically_replaced=real, confirmed=True,
                                           on_operation=record)
            return self.collect(config, license_id, result)

        self.start("Resetowanie… Nie odłączaj drukarki.", job, self.reset_done)

    def collect(self, config, license_id, result):
        if result.get("billing_state") in ("settled", "released", "none"):
            self.store.clear(license_id)
        pending = self.store.load(license_id)
        try:
            credit = self.controller.balance(config).get("credits_remaining")
        except Exception:
            credit = result.get("credits_remaining")
        return result, pending, credit

    def reset_done(self, data):
        result, self.pending, credit = data
        self.set_remaining(credit)
        if result.get("post_restart_verified") is True or (
                result.get("state") == "memory_verified" and result.get("billing_state") == "settled"):
            self.status_text("Reset zakończony pomyślnie. Użycie rozliczone.")
        elif result.get("post_restart_verified") is False:
            self.status_text("Nie potwierdzono resetu po restarcie. Użycie nie zostało rozliczone. Skontaktuj się ze sprzedawcą.", error=True)
        elif result.get("state") == "no_change":
            self.status_text("Nie było zmian do wykonania. Nie zużyto użycia.")
        elif result.get("state") == "memory_verified" and self.pending:
            self.status_text("Zapis potwierdzony. Uruchom ponownie drukarkę i sprawdź wynik.")
        elif result.get("billing_state") == "released":
            self.status_text("Reset nieudany. Użycie zostało zwrócone.", error=True)
        else:
            self.status_text("Nie udało się potwierdzić resetu. Nie ponawiaj zapisu; sprawdź wynik lub skontaktuj się ze sprzedawcą.", error=True)
        self.sync()
        if self.pending and result.get("restart_required") and result.get("reported"):
            QMessageBox.information(self, TITLE, "Wyłącz i ponownie włącz drukarkę. "
                                    "Gdy będzie gotowa, kliknij „Sprawdź po restarcie”.")

    def verify_pending(self):
        marker, license_id = self.pending, self.license_id
        config = self.selected_settings()
        if marker.transport == "sim":
            config = self.settings
            self.start("Sprawdzanie rozliczenia…", lambda: self.collect(
                config, license_id, self.controller.operation(config, marker.operation_id)), self.reset_done)
            return
        if not config or config.transport != marker.transport:
            return
        if not self.ask("Sprawdzenie resetu", "Czy drukarka została wyłączona, ponownie włączona i jest gotowa?",
                        "Tak, sprawdź"):
            return

        def job():
            state = self.controller.operation(config, marker.operation_id)
            if state.get("billing_state") == "held":
                state = self.controller.confirm(config, marker.operation_id, restart_confirmed=True)
            return self.collect(config, license_id, state)
        self.start("Sprawdzanie drukarki po restarcie…", job, self.reset_done)

    def closeEvent(self, event):
        if self.busy:
            self.status_text("Poczekaj na zakończenie bieżącej operacji.")
            event.ignore()
        else:
            event.accept()


def main(argv=None):
    parser = ArgumentParser(description=TITLE)
    parser.add_argument("--server", default=os.environ.get("PRINTER_LICENSE_SERVER"))
    parser.add_argument("--ca-file", default=os.environ.get("PRINTER_LICENSE_CA"))
    parser.add_argument("--sandbox", action="store_true", help="Włącz klucze testowe i symulator.")
    parser.add_argument("--insecure-sandbox", action="store_true", help="Jawna zgoda na HTTP dla sandbox w LAN.")
    parser.add_argument("--printer-ip", default="", help="Dodatkowy lokalny IP do wykrycia (diagnostyka).")
    parser.add_argument("--journal-dir", default="journals")
    parser.add_argument("--support", default=os.environ.get("PRINTER_SERVICE_SUPPORT", ""))
    args = parser.parse_args(argv)
    if not args.server:
        parser.error("Podaj --server lub ustaw PRINTER_LICENSE_SERVER.")
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    journal_path = Path(args.journal_dir).resolve()
    journal_path.mkdir(parents=True, exist_ok=True)
    # Protect local recovery markers against concurrent GUI instances.
    lock = QLockFile(str(journal_path / "desktop.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.warning(None, TITLE, "Aplikacja jest już otwarta. Zamknij poprzednie okno.")
        return 1
    window = Window(DesktopController(args.journal_dir), PendingStore(args.journal_dir),
                    args.server, ca_file=args.ca_file or "", sandbox=args.sandbox,
                    insecure_sandbox=args.insecure_sandbox, extra_ip=args.printer_ip,
                    support=args.support)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
