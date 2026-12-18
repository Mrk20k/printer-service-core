# Printer Service Core — v0.15.2

Prototyp silnika serwisowego Epson z trybem laboratoryjnym. Nie wymaga serwera WIC, nie modyfikuje WIC i nie wykorzystuje jego kodu ani danych. Wersja źródłowa Python 3.11+ (testowana offline na Python 3.12). Projekt zawiera oryginalną bazę i transport D4 ReInkPy na licencji AGPL-3.0-or-later; patrz LICENSE i UPSTREAM.md. Jest to wersja developerska, a nie gotowy produkt zamknięty lub certyfikowane narzędzie serwisowe.

## USB na Windows (od v0.7.1)

Na fizycznej L3160 potwierdzono identyfikację przez istniejący sterownik
Microsoft WinUSB (EPSON Utility, MI_02) oraz poprawne zamknięcie kanału D4.
Nowy adapter wykorzystuje PyUSB z jawnie ładowanym backendem `libusb-package`;
nie wymaga Zadig, nie zmienia sterowników, konfiguracji USB ani interfejsu
drukowania. Rozpoznaje wyłącznie pasujący deskryptor 04B8:1157, sprawdzony
interfejs serwisowy i jego dwa endpointy bulk. Tożsamość modelu i urządzenia
jest ponownie weryfikowana przez istniejący silnik. Inne modele/deskryptory
nie są automatycznie dopuszczane przez ten adapter.

Najpierw wykonaj test bez zapisu:

    py -3 -m pip install -e ".[usb]"
    py -3 -m printer_core usb-list
    py -3 -m printer_core identify --transport usb
    py -3 -m printer_core status --transport usb --model L3160 --decoded
    py -3 -m printer_core plan --transport usb --model L3160

Na Windows powyższe sprawdza istniejący EPSON Utility. Jeśli urządzeń jest kilka, podaj
`--usb-index` zgodnie z listą. Fizyczna identyfikacja została potwierdzona
odrębnym skryptem diagnostycznym; odczyt mapy i licencjonowany zapis przez USB
pozostają do potwierdzenia na sprzęcie. Kod nie zmienia API serwera v2; Ubuntu
z v0.7.0 nie wymaga aktualizacji na potrzeby testu USB. Na Linuxie zachowano
dotychczasową ścieżkę ReInkPy/PyUSB.

## Wdrożenie serwera Linux (od v0.7.0)

[Instrukcja wdrożenia serwera](docs/PRODUCTION_SERVER.md): systemd, nginx,
prywatny socket, LAN HTTPS, ścieżka do publicznego certyfikatu, lokalna
administracja i zweryfikowane kopie zapasowe. API v2 pozostaje bez zmian.
Przed publiczną sprzedażą wymagane są testy na docelowej maszynie.

## Serwer licencyjny (od v0.4.0)

Osobny serwer Linux: FastAPI/Uvicorn, SQLite, klucze i kredyty; klient pobiera ramki z serwera, a następnie komunikuje się z drukarką lokalnie. Instalacja, konfiguracja LAN/HTTPS i testy: **[Instrukcja serwera licencyjnego](docs/LICENSE_SERVER.md)**.

Sprzedaż kodów poza systemem (np. Allegro) z unikatowym identyfikatorem zamówienia. Kredyty LIVE są rezerwowane przy wydaniu komend i rozliczane po ponownym odczycie po restarcie; niepowodzenia po wydaniu komend wymagają weryfikacji i ewentualnego zwolnienia rezerwacji. Jest to MVP dla zaufanej sieci lokalnej, nie publiczny serwer płatności. Przepływ live jest wyłączony domyślnie; nie zmieniono dotychczasowego trybu developerskiego i jego zabezpieczeń.

## Minimalistyczna aplikacja okienkowa (od v0.6.0)

Qt 6 (PySide6 Essentials), Windows / Linux. Interfejs klienta licencyjnego API v2, oparty na projekcie użytkownika. Od v0.10.0 wczytanie klucza automatycznie rozpoczyna wykrywanie, a o kompatybilności fizycznego modelu decyduje serwer. API v2 zachowuje zgodność dla dotychczasowych kluczy; od v0.12.0 dostępny jest tryb diagnostyczny; od v0.13.0 rejestr niepowodzeń diagnostycznych (schemat 5). Instalacja dodatku GUI w katalogu repozytorium i test przez publiczny serwer HTTPS:

    python -m pip install -e ".[gui]"
    python -m printer_license.gui --server https://api.papersreset.pl --sandbox

Na Windows użyj `py -3` zamiast `python`. Parametry serwera są ustalane przy uruchomieniu, nie są wyświetlane kupującemu. W produkcji można przekazać `PRINTER_LICENSE_SERVER`, `PRINTER_LICENSE_CA` i `PRINTER_SERVICE_SUPPORT` w konfiguracji dystrybucji. Publiczny klient HTTPS wysyła własny opisowy nagłówek `User-Agent` (bez klucza ani danych drukarki).

**Test:** wklej klucz PSC-S, kliknij Wczytaj. GUI samo wybierze symulator Epson L3160 (bez wyszukiwania sprzętu). Kliknij Zresetuj i potwierdź. Klucze sandbox nie pozwalają na operacje na fizycznych drukarkach. Każdy nowy test zaczyna się od sztucznego stanu i udany test zużywa jedno użycie testowe. Przy HTTP konieczna jest jawna flaga `--insecure-sandbox` i lokalny serwer.

**Fizyczne urządzenie:** serwer HTTPS z włączonym live, zaufany certyfikat, klucz PSC-L. Opcjonalnie wskaż plik CA flagą `--ca-file`. Po wczytaniu klucza z dostępnymi użyciami GUI wyszukuje USB i Wi-Fi w tle (ręczny wybór nadal dostępny). Jedną drukarkę wybiera automatycznie; w przypadku tego samego modelu i numeru seryjnego na obu transportach preferuje USB. Przy kilku różnych drukarkach użytkownik musi wybrać urządzenie. Jeśli nic nie znaleziono, GUI pokazuje instrukcję podłączenia i umożliwia odświeżenie. Przy oczekującym potwierdzeniu wcześniejszej operacji pierwszeństwo ma dokładny numer seryjny i pierwotny transport.

Wybrana drukarka jest ponownie identyfikowana, a klient przekazuje model, numer seryjny, producenta i dostępny firmware w autoryzowanym `POST /v2/prepare`. Serwer wybiera profil, klient waliduje plan i wykonuje wyłącznie odczyt. Brak zgodnego profilu, brak urządzenia lub brak użyć blokują reset. Samo wykrywanie i podgląd nie dokonują zapisu do pamięci ani nie zużywają użycia. Dopiero jawne potwierdzenie fizycznej wymiany absorbera i zgodności planu umożliwia `POST /v2/authorize`; rozliczenie odbywa się po weryfikacji.

**Diagnostyka bez resetu (v0.12.0):** kod PSC-D, generowany w panelu administratora, umożliwia sprawdzenie fizycznej drukarki i aktualnego presetu bez zapisu EEPROM, rozliczenia lub automatycznego zatwierdzania zgodności. [Dokumentacja](docs/DIAGNOSTICS.md).

**Rozszerzanie zgodności (v0.11.0):** lokalna zakładka Drukarki rejestruje modele, umożliwia wystawienie jednorazowego kodu testu fizycznego oraz automatycznie zmienia status z „Testowana” na „Przetestowana” po pełnej weryfikacji po restarcie. Trzy statusy modeli: Dodana, Testowana, Przetestowana. Włączenie profilu dla klientów wymaga osobnego potwierdzenia. Dotychczasowy L3160 pozostaje dopuszczony z odnotowanym zakresem wcześniejszego testu. Profile wymagające przeglądu nie są wydawane. Nowy zgodny profil nie wymaga osobnej listy po stronie klienta; nowy transport USB może wymagać aktualizacji aplikacji. Zobacz [katalog i aktualizację serwera](docs/PRINTER_CATALOG.md).

Wi-Fi wyszukuje przez standardowe zapytanie identyfikacyjne SNMP (bez zapisu), na maksymalnie trzech aktywnych bezpośrednio podłączonych podsieciach prywatnych, każda ograniczona do /24. Poszerzone sieci, izolacja klientów Wi-Fi, wyłączony SNMP lub nietypowe sterowniki mogą uniemożliwić wykrycie. Opcjonalny argument diagnostyczny `--printer-ip` dodaje jawnie wskazany lokalny prywatny adres do wyszukania. USB na Windows korzysta z istniejącego EPSON Utility (WinUSB) dla sprawdzonego deskryptora L3160; nie z portu USBPRINT. Aplikacja nie instaluje i nie podmienia sterowników. Identyfikację D4 na fizycznej drukarce potwierdzono; odczyt kompletnej mapy, zapis i automatyczne wyszukiwanie wymagają testu.

Po zakończeniu zapisu na sprzęcie uruchom drukarkę ponownie i kliknij **Sprawdź po restarcie**. Rozliczenie użycia pozostaje po stronie serwera. Lokalny marker oczekującej operacji zapisany w `journals/` pomaga wznowić sprawdzenie po ponownym uruchomieniu aplikacji i ponownym wczytaniu klucza. Klucz nie jest zapisywany. Nie ponawiaj zapisu w razie niepotwierdzonej operacji; rezerwację w niejednoznacznym przypadku rozpatruje administrator.

Testy okna Qt: `python -m unittest discover -s tests -v` po instalacji dodatku GUI. Testy korzystają z trybu offscreen i atrap drukarek. Qt for Python jest dostępne w opcjach LGPLv3/GPLv3 i komercyjnej; dystrybucja musi spełniać warunki wybranej licencji oraz licencji pozostałych komponentów projektu (AGPL-3.0-or-later). Nie przygotowano jeszcze instalatora ani finalnego pakietu komercyjnego.

## Bezpieczeństwo i ograniczenia

- **Domyślnie działa symulator.** Na L3160 potwierdzono odczyt SNMP, zapis EEPROM i jego trwałość po restarcie w trybie developerskim. Nie potwierdzono odblokowania wcześniej zablokowanej drukarki ani pełnego przepływu licencjonowanego na fizycznym sprzęcie. Testy automatyczne korzystają z symulacji i lokalnych fixture.
- Reset dotyczy wyłącznie licznika. Fizyczny absorber musi zostać wymieniony lub odpowiednio obsłużony przed zapisem.
- Nie wykonuj zapisów na urządzeniu, do którego nie masz uprawnień.
- Bez `--apply`, jawnego potwierdzenia obsługi absorbera i zgodnego numeru seryjnego nie ma zapisów EEPROM.
- Model musi odpowiadać wykrytemu modelowi, profil musi być jednoznaczny. Brak danych, odczytu, kluczy lub potwierdzenia = odmowa.
- Dla rodziny L3250 / ET-2812 i powiązanych modeli zapis na żywym sprzęcie jest **zablokowany**, ponieważ istnieją wersje firmware wymagające dodatkowej procedury zakończenia resetu, której ReInkPy z tego archiwum nie zawiera. Symulator może testować same mapy liczników. Nie zdejmuj zabezpieczenia bez weryfikacji procedury i konkretnego firmware.
- Po potwierdzeniu każdego zapisu silnik wykonuje odczyt zwrotny. Wynik `memory_verified` oznacza wyłącznie zgodność pamięci. Po restarcie sprawdź stan drukarki. Nie oznacza to potwierdzonego odblokowania.
- Zapis w EEPROM nie jest transakcją atomową. Dziennik JSONL zachowuje wartości przed zapisem i rejestruje zamiary. Po błędzie silnik przerywa; nie ponawia zapisów ani nie przywraca pamięci w ciemno. Odzyskiwanie z kopii jest odrębną, jawną operacją; nie uruchamia się automatycznie po błędzie. Przywracanie na sprzęcie jest eksperymentalne i ograniczone do L3160.
- Nie modyfikuj sterowników drukarki na potrzeby testu bez świadomości skutków. USB wykorzystuje dołączony transport D4 ReInkPy przez PyUSB/libusb (na Windows istniejący WinUSB EPSON Utility, nie USBPRINT). SNMP działa na jawnie wskazanym lokalnym IPv4 i może być wyłączone w firmware. SNMPv1 nie szyfruje komunikacji: używaj wyłącznie zaufanej sieci lokalnej.
- Numer seryjny i stan pamięci w lokalnych dziennikach są danymi urządzenia; chroń katalog przed dostępem osób nieuprawnionych. Klient licencyjny przesyła do serwera tożsamość urządzenia i dane niezbędne do autoryzacji oraz weryfikacji; LIVE wymaga HTTPS.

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

### Tryb laboratoryjny (od v0.2.0)

**Pełny cykl jest wyłącznie symulowany**; klient odrzuca `--transport snmp` i `--transport usb` dla `lab-cycle` oraz `simulate-overflow`, zanim otworzy połączenie. Nie jest to procedura ustawiania rzeczywistej blokady drukarki.

Uruchom w katalogu repozytorium (PowerShell: zamień `python` na `py -3`):

    python -m printer_core lab-cycle --transport sim --model L3160 --backup-file backups/lab-sim.backup.json --apply --confirm-serial SIMULATED-0001

W jednym procesie powstaje kopia, następuje reset, syntetyczny błąd przepełnienia, drugi reset i przywrócenie dokładnie wszystkich bajtów kopii. Oczekiwane wartości **syntetycznego** licznika: 30, 0, 100, 0, 30%. Oczekiwane stany: idle, idle, error, idle, idle. To sztuczne jednostki i zachowanie symulatora, nie zmierzona wartość progowa firmware. Symulator jest ulotny, więc osobne uruchomienia nie zachowują poprzedniego stanu. Brak `--apply` oznacza podgląd bez tworzenia kopii i zapisu EEPROM.

Można również podejrzeć sam plan sztucznego przepełnienia:

    python -m printer_core simulate-overflow --transport sim --model L3160

Dane diagnostyczne ST2 można odczytać jako HEX (domyślnie) lub JSON. Przykład bez sprzętu:

    python -m printer_core status --transport sim --model L3160 --decoded

Dekoder sprawdza długość ST2, rozpoznaje status, kod błędu i numer seryjny ASCII, zachowuje także nieznane pola jako HEX. Nie interpretuje wszystkich liczników ani nie zmienia formatu numeru seryjnego używanego do potwierdzeń zapisów.

### Kopia i odzyskiwanie L3160

1. **Kopia jest bezpiecznym odczytem** wszystkich komórek mapy resetu i ewentualnego etapu końcowego — nie jest pełnym zrzutem EEPROM:

       python -m printer_core backup --transport snmp --ip 192.168.1.50 --model L3160 --backup-file backups/l3160-before.backup.json

2. Odczytaj status:

       python -m printer_core status --transport snmp --ip 192.168.1.50 --model L3160 --decoded

3. Podgląd przywrócenia (bez zapisu):

       python -m printer_core restore --transport snmp --ip 192.168.1.50 --model L3160 --backup-file backups/l3160-before.backup.json

Kopia zapisywana jest w nowym pliku (istniejący plik nigdy nie jest nadpisywany). Zawiera numer seryjny, model, znany firmware, identyfikator profilu, wartości, identyfikator kopii, datę, rodzaj transportu (symulator/sprzęt) i SHA-256. Suma kontrolna wykrywa przypadkowe uszkodzenia, nie jest podpisem bezpieczeństwa ani dowodem autentyczności pliku. Zachowaj oryginalną kopię i chroń ją przed zmianami.

Przywrócenie na fizycznym L3160 wymaga wszystkich flag: `--apply --absorber-serviced --no-printing-since-backup --confirm-serial` (wartość dokładnie jak z `identify`). Weryfikuje tożsamość, profil, komplet adresów, stan kopii i stan pamięci. Zapis jest dozwolony tylko gdy każdy bieżący bajt jest identyczny z kopią lub przewidzianą wartością resetu. Jeśli od kopii drukowano, czyszczono głowicę, wystąpiło inne zdarzenie wpływające na stan absorbera albo nie masz pewności co do stanu, nie potwierdzaj tych warunków. Nie wolno używać przywracania do sztucznego zaniżania liczników. Dla fizycznego sprzętu bez serwisu absorbera na tym etapie wykonuj tylko odczyt.

W razie błędu zachowywane są kopia i dziennik; nie ma ponawiania operacji w ciemno. Po restarcie firmware może zmienić dodatkowe adresy i flagi, których nie zawiera mapa — przywrócenie tych dziesięciu bajtów nie gwarantuje odzyskania całego stanu drukarki. Fizycznego przepełnienia, zapisu, restartu ani odblokowania w L3160 nie weryfikowano w tej wersji.

Wszystkie realne kopie i dzienniki trzymaj w ignorowanym katalogu `backups/` i `journals/`, nie commituj danych urządzeń do GitHub. Nową kopię zapisuj pod inną nazwą.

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
    python -m printer_core plan --transport usb --usb-index 0 --model L3160

Jeśli interfejs jest niedostępny, nie wymieniaj sterownika bez potrzeby. Skorzystaj z SNMP, jeżeli model i firmware obsługują polecenia EEPROM w sieci, lub zweryfikuj interfejs EPSON Utility w Menedżerze urządzeń.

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
      lab.py          — kopie, przywracanie, scenariusz laboratoryjny
      status.py       — dekoder ST2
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

Wersja 0.4.0 zawiera odrębny licencjonowany przepływ z generatorem komend na serwerze i rozliczeniami SQLite. Repozytorium nadal zawiera lokalny tryb developerski z bazą modeli. Nie wydawaj prototypu jako odpornego na obchodzenie płatnego klienta — statyczne ramki nie są chronione przed powtórzeniem na poziomie firmware.

## Testy

`tests/test_core.py` sprawdza m.in. porównanie ramek z opublikowaną dokumentacją EPSON-CTRL, symulowane zapisy dla sześciu modeli, ochronę przed wyborem innego modelu, brak zapisu bez potwierdzenia, błąd odczytu, ignorowany zapis, awarię łącza, walidację odpowiedzi SNMP, blokadę niezweryfikowanej procedury końcowej i test rozszerzalności profilu.

`tests/test_lab.py` sprawdza pełny cykl L3160, brak połączenia ze sprzętem w trybie syntetycznym, integralność kopii, odrzucanie niezgodnych tożsamości i profili, przerwany zapis, blokady przywracania i dekoder ST2.

## Lokalny panel administratora

Panel webowy na Ubuntu (osobna usługa, dostęp tylko z localhost): [instrukcja instalacji i obsługi](docs/ADMIN_PANEL.md).

## Instalator Windows i strona pobierania

[Instrukcja budowania testowej wersji i wdrożenia strony PaperReset z Turnstile](docs/WINDOWS_RELEASE.md).

### Windows USBPRINT – eksperymentalna diagnostyka (0.15.2)

USBPRINT to natywny sterownik drukowania Windows, odrębny od zweryfikowanego
EPSON Utility/WinUSB. Klucz PSC-D uruchamia również wykrywanie obecnych
interfejsów USBPRINT Epson i odczyt identyfikatora IEEE1284. D4 testujemy
wyłącznie dla zaobserwowanego PID 0885 / modelu SX235W; inne PID są raportowane
bez prób D4. Nazwa „Epson Stylus SX235” jest mapowana na SX235W tylko w tym
diagnostycznym transporcie. Jeżeli odpowiedź di nie zawiera SN, program wymaga
numeru seryjnego z ST2 tej samej sesji; ścieżka USB nie zastępuje numeru.

Transport nie przyjmuje poleceń zapisu EEPROM, nie instaluje ani nie zmienia
sterowników, nie zużywa kredytów i nie weryfikuje modelu do sprzedaży. Nie należy
uruchamiać diagnostyki podczas drukowania lub działania innych narzędzi Epson.
W razie problemu z zakończeniem D4 zamknij aplikację i normalnie uruchom drukarkę
ponownie przed kolejną próbą. Na fizycznym SX235W potwierdzono otwarcie,
IEEE1284, inicjalizację D4 i odpowiedź di; odczyt ST2 i EEPROM pozostaje
niepotwierdzony. Wersja 0.15.2 odrzuca powtórzoną odpowiedź di w miejsce ST2
i czeka w ograniczonym czasie na właściwy status, bez ponawiania polecenia.
Nie przyjmuje ścieżki Windows jako numeru seryjnego. W 0.15.2 kanał D4 rev 0x20
żąda jednego kredytu transmisji, uwzględnia grant OpenChannelReply i odrzuca
nieudane żądanie kredytu przed wysłaniem polecenia odczytu.

Raporty w panelu Diagnostyka zawierają ograniczoną listę etapów USBPRINT,
PID, MI, kod błędu Windows (gdy dostępny) i odpowiedzi serwisowe. Nie wysyłają
pełnej ścieżki urządzenia ani surowych danych kolejki wydruku. Raporty v0.14
pozostają zgodne. Wersja 0.15.2 dodaje opcjonalne nagłówki ramek D4
i numeryczne komunikaty kanału transakcyjnego (bez danych drukowania).
Przed instalacją klienta 0.15.2 zaktualizuj serwer i panel istniejącym
skryptem `sudo bash deploy/upgrade-catalog.sh` (schemat 5 bez nowej migracji,
kopia bazy i kontrola nierozliczonych operacji).
