# Printer Service Core — v0.1.0

Pierwszy prototyp silnika serwisowego Epson. Nie wymaga serwera WIC, nie modyfikuje WIC i nie wykorzystuje jego kodu ani danych. Wersja źródłowa Python 3.11+ (testowana offline na Python 3.12). Projekt zawiera oryginalną bazę i transport D4 ReInkPy na licencji AGPL-3.0-or-later; patrz LICENSE i UPSTREAM.md. Jest to wersja developerska, a nie gotowy produkt zamknięty lub certyfikowane narzędzie serwisowe.

## Bezpieczeństwo i ograniczenia

- **Domyślnie działa symulator.** Wszystkie testy są offline; żadnej fizycznej drukarki nie testowano.
- Reset dotyczy wyłącznie licznika. Fizyczny absorber musi zostać wymieniony lub odpowiednio obsłużony przed zapisem.
- Nie wykonuj zapisów na urządzeniu, do którego nie masz uprawnień.
- Bez `--apply`, jawnego potwierdzenia obsługi absorbera i zgodnego numeru seryjnego nie ma zapisów EEPROM.
- Model musi odpowiadać wykrytemu modelowi, profil musi być jednoznaczny. Brak danych, odczytu, kluczy lub potwierdzenia = odmowa.
- Dla rodziny L3250 / ET-2812 i powiązanych modeli zapis na żywym sprzęcie jest **zablokowany**, ponieważ istnieją wersje firmware wymagające dodatkowej procedury zakończenia resetu, której ReInkPy z tego archiwum nie zawiera. Symulator może testować same mapy liczników. Nie zdejmuj zabezpieczenia bez weryfikacji procedury i konkretnego firmware.
- Po potwierdzeniu każdego zapisu silnik wykonuje odczyt zwrotny. Wynik `memory_verified` oznacza wyłącznie zgodność pamięci. Po restarcie sprawdź stan drukarki. Nie oznacza to potwierdzonego odblokowania.
- Zapis w EEPROM nie jest transakcją atomową. Dziennik JSONL zachowuje wartości przed zapisem i rejestruje zamiary. Po błędzie silnik przerywa; nie ponawia zapisów ani nie przywraca pamięci w ciemno. Odzyskiwanie z kopii wymaga odrębnej, zweryfikowanej procedury serwisowej — nie jest automatycznie zaimplementowane.
- Nie modyfikuj sterowników drukarki na potrzeby testu bez świadomości skutków. USB wykorzystuje dołączony transport D4 ReInkPy przez PyUSB/libusb, **nie** natywny Windows USBPRINT. SNMP działa na jawnie wskazanym lokalnym IPv4 i może być wyłączone w firmware. SNMPv1 nie szyfruje komunikacji: używaj wyłącznie zaufanej sieci lokalnej.
- Numer seryjny i stan pamięci w lokalnych dziennikach są danymi urządzenia; chroń katalog przed dostępem osób nieuprawnionych. Wersja nie udostępnia tych danych zdalnie.

## Uruchomienie (Windows PowerShell lub CMD)

Rozpakuj ZIP, przejdź do katalogu `printer-service-core`. Jeśli masz Python 3.11 lub 3.12, do podstawowych testów nie musisz instalować żadnych pakietów. Polecenia używają `python` (na Windows można zastąpić je `py -3.12`).

### Test offline

    python -m unittest discover -s tests -v
    python -m printer_core models --filter L3150
    python -m printer_core plan --model L3150

Symulowany zapis (nie komunikuje się z drukarką):

    python -m printer_core reset --model L3150 --apply --absorber-serviced --confirm-serial SIMULATED-0001

Symulowany błąd transportu:

    python -m printer_core reset --model L3150 --apply --absorber-serviced --confirm-serial SIMULATED-0001 --fault disconnect

Dzienniki powstają w `journals/` lub w katalogu podanym przez `--journal-dir`.

### Pierwszy test na fizycznej drukarce — wyłącznie odczyt

SNMP: połącz komputer i drukarkę z tą samą zaufaną siecią lokalną. Zastąp przykładowy adres faktycznym adresem własnej drukarki.

    python -m printer_core identify --transport snmp --ip 192.168.1.50
    python -m printer_core plan --transport snmp --ip 192.168.1.50 --model L3150
    python -m printer_core status --transport snmp --ip 192.168.1.50 --model L3150

Jeżeli lokalna drukarka używa innej wartości SNMP community, ustaw zmienną środowiskową PRINTER_SNMP_COMMUNITY. Nie umieszczaj jej w kodzie ani w publicznych logach.

USB (opcjonalna zależność `pyusb`, wymagany działający backend libusb oraz uprawnienia do interfejsu urządzenia; zależnie od systemu potrzebna będzie konfiguracja środowiska):

    python -m pip install ".[usb]"
    python -m printer_core usb-list
    python -m printer_core identify --transport usb --usb-index 0
    python -m printer_core plan --transport usb --usb-index 0 --model L3150

Jeśli interfejs jest niedostępny, nie wymieniaj sterownika bez potrzeby. Skorzystaj z SNMP, jeżeli model i firmware obsługują polecenia EEPROM w sieci, lub przygotuj dedykowany adapter USBPRINT na Windows.

Dopiero po potwierdzeniu rozpoznania urządzenia, odczytu profilu, prawidłowej procedury danego firmware oraz fizycznej obsługi absorbera można rozważyć zapis. Polecenie `reset` bez `--apply` pozostaje odczytem. Do realnego zapisu wymagane są jednocześnie `--apply --absorber-serviced --confirm-serial` i rzeczywisty, wykryty numer seryjny; nie zastępuj go wartością symulatora. Brak serialu z drukarki oznacza, że operacja jest blokowana. W razie niepowodzenia nie próbuj kolejnego resetu w ciemno.

## Architektura

    printer_core/
      models.py       — kontrakty ProfileRepository, Transport, Journal
      profiles.py     — adapter lokalnej bazy TOML (zamienny na SQL/API)
      protocol.py     — kodowanie EPSON-CTRL i parsing odpowiedzi EEPROM
      engine.py       — plan, potwierdzenia, zapis, weryfikacja, przerwanie
      journal.py      — trwały dziennik JSONL
      snmp.py         — transport SNMPv1 GET (biblioteka standardowa)
      transports.py   — symulator oraz adapter USB/D4
      cli.py          — cienki interfejs, bez logiki serwisowej
    reinkpy/          — niezmienione moduły upstream i baza Epson
    tests/            — testy offline protokołu, silnika i awarii
    upstream/         — pozostałe oryginalne materiały i licencja

### API dla przyszłego GUI, SQL, serwera

```python
from printer_core.profiles import TomlProfiles
from printer_core.transports import Simulator
from printer_core.engine import ResetEngine
from printer_core.journal import JsonlJournal

profiles = TomlProfiles()
transport = Simulator("L3150", profiles)
engine = ResetEngine(transport, profiles, JsonlJournal("journals"))
plan = engine.prepare("L3150")  # odczyt, mapa zmian, bez zapisu
result = engine.execute(plan,
    absorber_serviced=True, confirmed_serial="SIMULATED-0001")
print(result.state)
```

ProfileRepository jest wstrzykiwane, więc przyszły SQLProfileRepository może zwracać ten sam obiekt Profile bez zmian w silniku. Journal może być zastąpiony implementacją transakcyjną. Transport umożliwia dodanie Windows USBPRINT. Profile.completion_masks obsługuje jawnie zdefiniowaną modyfikację bitową po zapisie liczników — dopiero po odrębnej weryfikacji konkretnego modelu i firmware. Test tego rozszerzenia jest syntetyczny, nie jest dowodem poprawnej procedury sprzętowej.

Docelowy płatny system wymaga dodatkowego oddzielenia generatora komend od klienta: obecny prototyp pracuje z lokalną bazą i wykonuje komendy bezpośrednio. W późniejszej wersji generator i ProfileRepository można umieścić na serwerze oraz wprowadzić podpisane, rozliczane pakiety. Nie wydawaj aktualnego prototypu jako zabezpieczonego klienta płatnego — zawiera bazę lokalną.

## Testy

`tests/test_core.py` sprawdza m.in. porównanie ramek z opublikowaną dokumentacją EPSON-CTRL, symulowane zapisy dla sześciu modeli, ochronę przed wyborem innego modelu, brak zapisu bez potwierdzenia, błąd odczytu, ignorowany zapis, awarię łącza, walidację odpowiedzi SNMP, blokadę niezweryfikowanej procedury końcowej i test rozszerzalności profilu.
