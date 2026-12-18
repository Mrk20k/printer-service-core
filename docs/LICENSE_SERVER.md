# Serwer licencyjny v0.4.0 — MVP w sieci lokalnej

> Aktualne wdrożenie systemowe v0.7.0: [PRODUCTION_SERVER.md](PRODUCTION_SERVER.md). Poniższe polecenia pozostają do testów developerskich.
## Architektura

Na komputerze z Linuksem działają API (FastAPI/Uvicorn), baza SQLite i generator komend korzystający z profili Epson. Na komputerze użytkownika działa klient, który identyfikuje drukarkę i komunikuje się lokalnie przez SNMP/D4. Serwer nie potrzebuje adresu IP drukarki ani dostępu do jej sieci.

```text
Użytkownik + klucz
        |
   Klient Windows/Linux -------- HTTPS -------- Serwer Linux
        |                                     |         |
   SNMP / USB                                 SQLite    Profile/ramki
        |
   Drukarka
```

- `sandbox`: symulator L3160 i celowo fikcyjne klucze serwisowe. Licencje testowe nie otrzymują rzeczywistych ramek zapisujących z bazy Epson.
- `live`: obecnie jedynie L3160, na którym poprzednio potwierdzono trwały zapis przez SNMP. Domyślnie wyłączony. Wymaga HTTPS i jawnego włączenia po stronie serwera. USB nie zostało potwierdzone na rzeczywistym sprzęcie.
- Klucz jest losowym tokenem o 256 bitach entropii. W bazie zapisuje się jego SHA-256, nie sam klucz. Klucz pokazany podczas wydawania należy zachować; nie można go odzyskać z listy kluczy.
- Jedna operacja obejmuje pełną zatwierdzoną mapę resetu jednego urządzenia, a nie pojedynczy bajt EEPROM.
- Użytkownik może użyć klucza na kolejnych urządzeniach do wyczerpania kredytów. Każde zezwolenie jest związane z identyfikatorem operacji, modelem, numerem seryjnym, firmware (jeśli znany) i odciskiem profilu.
- Serwer generuje ramki odczytu i zapisu; klient nie potrzebuje lokalnej bazy do licencjonowanego resetu. Wersja developerska nadal zawiera poprzedni lokalny core z bazą. Nie jest to jeszcze rozdzielona dystrybucja handlowa.
- Sprzedaż i płatność odbywają się poza systemem (np. Allegro), a administrator wydaje kod po potwierdzeniu opłaconego zamówienia. Można dołączyć unikatowy identyfikator zamówienia, bez zapisywania e-maila kupującego. Nie ma jeszcze automatycznej integracji Allegro ani wysyłki maili.

## 1. Instalacja serwera (Linux)

Wymagany Python 3.11 lub nowszy, Git i działająca sieć. Jeżeli zmiany są jeszcze w pull requeście, sklonuj gałąź `feature/license-server`. Po scaleniu wystarczy `main`.

```bash
git clone -b feature/license-server https://github.com/Mrk20k/printer-service-core.git
cd printer-service-core
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install '.[server]'
python -m printer_license init
python -m printer_license issue --kind sandbox --credits 3 --label test-lan
```

Na Debianie/Ubuntu, jeśli brakuje Git, modułu venv lub OpenSSL, można je doinstalować odpowiednio z pakietów dystrybucji (`git`, `python3-venv`, `openssl`). Starszy Linux może wymagać osobnej instalacji Pythona 3.11+.

Polecenie `issue` wypisze `license_id`, `key`, rodzaj i saldo. Zachowaj klucz w prywatnym miejscu. Nie wstawiaj go do plików repozytorium lub poleceń Git.

Domyślna baza: `license-state/licenses.sqlite3`. Lokalna administracja i serwer muszą używać tej samej bazy i tego samego katalogu roboczego. Inną ścieżkę podaj przed komendą (`python -m printer_license --db /sciezka/licenses.sqlite3 keys`) albo przez `PRINTER_LICENSE_DB`.

Sprawdź adres IP komputera Linux:

```bash
ip -4 addr show
```

W następnych przykładach `192.168.31.10` to wyłącznie przykładowy adres serwera, nie drukarki. Zastąp go rzeczywistym ip.

### Krótki test LAN — tylko sandbox, bez TLS

```bash
python -m printer_license serve --host 0.0.0.0 --port 8080 --insecure-sandbox
```

Serwer bez TLS wymaga jawnego `--insecure-sandbox` i odrzuca klucze live. Dostęp do portu ogranicz w zaporze Linuksa do zaufanej sieci lokalnej. Nie przekierowuj portu na routerze do internetu. Nie wysyłaj prawdziwych tokenów przez HTTP.

Na Windows sprawdź połączenie (PowerShell):

```powershell
Test-NetConnection -ComputerName 192.168.31.10 -Port 8080
Invoke-RestMethod "http://192.168.31.10:8080/health"
```

Oczekiwany rezultat: `status: ok`, `api_version: 2`.

## 2. Test klienta z Windows

Zaktualizuj swoją kopię repozytorium, wybierz gałąź z funkcją licencyjną lub `main` po scaleniu. Klient wymaga jedynie standardowej biblioteki Pythona (opcjonalne USB nadal wymaga PyUSB/libusb). Na Windows nie instaluj dodatku serwerowego, o ile nie testujesz API lokalnie.

```powershell
git fetch origin
git switch feature/license-server
py -3 -m printer_core --version
py -3 -m printer_license.client balance --server http://192.168.31.10:8080 --insecure-sandbox
```

Klient poprosi o testowy klucz `PSC-S-...` bez wyświetlania znaków. Można także użyć zmiennej środowiskowej `PRINTER_LICENSE_KEY`; nie wpisuj tokenu w historię poleceń ani trwale do konfiguracji.

Podgląd bez pobrania kredytu:

```powershell
py -3 -m printer_license.client reset --server http://192.168.31.10:8080 --insecure-sandbox --transport sim --model L3160
```

Reset symulatora przez serwer licencji:

```powershell
py -3 -m printer_license.client reset --server http://192.168.31.10:8080 --insecure-sandbox --transport sim --model L3160 --apply --confirm-serial SIMULATED-0001
```

Przy trzech początkowych kredytach oczekuj `memory_verified`, `billing_state: settled`, `debited: 1`, `reserved: 0`, `credits_remaining: 2`, `reported: true`. W trybie sandbox rozliczamy zweryfikowaną pamięć bez fizycznego restartu, a nieudany raport automatycznie zwalnia rezerwację. Każde nowe uruchomienie symulatora zaczyna od syntetycznego napełnienia i może zużyć kolejny testowy kredyt. Nie komunikuje się z rzeczywistą drukarką.

## 3. HTTPS w sieci LAN

Na swoim Linuxie wygeneruj lokalny certyfikat serwera dla jego rzeczywistego IP. Poniżej prosty certyfikat samopodpisany do MVP, nie publiczny certyfikat produkcyjny. Przed rozpoczęciem zatrzymaj poprzedni serwer HTTP (Ctrl+C).

```bash
umask 077
mkdir -p tls
SERVER_IP=192.168.31.10
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 90 \
  -keyout tls/server.key -out tls/server.crt -subj "/CN=$SERVER_IP" \
  -addext "subjectAltName=IP:$SERVER_IP" \
  -addext "basicConstraints=critical,CA:FALSE" \
  -addext "keyUsage=digitalSignature,keyEncipherment" \
  -addext "extendedKeyUsage=serverAuth"
python -m printer_license serve --host 0.0.0.0 --port 8443 --certfile tls/server.crt --keyfile tls/server.key
```

Przenieś do Windows **wyłącznie publiczny** `server.crt`, np. zaufanym nośnikiem lub SCP, i zweryfikuj jego pochodzenie. Prywatny `server.key` pozostaje na serwerze. Nie wyłączaj weryfikacji TLS. Zegar obu komputerów powinien być poprawnie zsynchronizowany.

```powershell
py -3 -m printer_license.client balance --server https://192.168.31.10:8443 --ca-file .\server.crt
py -3 -m printer_license.client reset --server https://192.168.31.10:8443 --ca-file .\server.crt --transport sim --model L3160 --apply --confirm-serial SIMULATED-0001
```

Certyfikat jest sprawdzany razem z jego SAN; inny adres IP, niezaufany certyfikat lub zmiana certyfikatu skutkują odmową połączenia. Przed końcem ważności wygeneruj/przedłuż certyfikat i w bezpieczny sposób zaktualizuj zaufany plik u klienta.

### Włączenie LIVE

Dopiero po pomyślnych testach z sandbox, zabezpieczeniu serwera HTTPS i fizycznej obsłudze absorbera:

```bash
python -m printer_license issue --kind live --credits 5 --label live-test
python -m printer_license serve --host 0.0.0.0 --port 8443 --certfile tls/server.crt --keyfile tls/server.key --enable-live
```

Z klienta na Windows **najpierw podgląd** (adres IP drukarki to oddzielne urządzenie):

```powershell
py -3 -m printer_license.client reset --server https://192.168.31.10:8443 --ca-file .\server.crt --transport snmp --ip 192.168.31.50 --model L3160
```

Zastąp oba przykładowe adresy IP rzeczywistymi. Właściwe wykonanie wymaga kolejno `--apply --absorber-serviced --confirm-serial NUMER_Z_IDENTIFY`. Nie potwierdzaj obsługi absorbera, jeśli jej nie wykonano. Dla wyzerowanego już licznika serwer zwróci `no_change` i nie zarezerwuje kredytu. Po udanym zapisie `memory_verified` w trybie LIVE nadal oznacza **rezerwację**, a nie ostateczne zużycie kodu. Dopiero po ponownym uruchomieniu drukarki wykonaj **wyłącznie odczyt** przez:

```powershell
py -3 -m printer_license.client confirm --server https://192.168.31.10:8443 --ca-file .\server.crt --transport snmp --ip 192.168.31.50 --model L3160 --operation-id IDENTYFIKATOR_OPERACJI --restart-confirmed
```

Potwierdzenie sprawdza ponownie numer seryjny, pełną mapę resetu oraz status ST2 (idle, bez kodu błędu) i przesyła wyniki do serwera. Tylko gdy wszystkie warunki są spełnione, kredyt zostaje rozliczony. Nie jest to dowód kryptograficzny restartu ani gwarancja skasowania każdej możliwej blokady firmware. Przy niezgodności rezerwacja pozostanie do weryfikacji. Nie ponawiaj zapisu w ciemno.

Sprawdzenie rozliczenia bez komunikacji z drukarką, np. po utracie odpowiedzi:

```powershell
py -3 -m printer_license.client operation --server https://192.168.31.10:8443 --ca-file .\server.crt --operation-id IDENTYFIKATOR_OPERACJI
```

## 4. Sprzedaż kodów i rozliczenia

Po opłaceniu zamówienia na Allegro wydaj jeden kod z odpowiednią liczbą kredytów:

```bash
python -m printer_license issue --kind live --credits 1 --order-ref allegro:IDENTYFIKATOR_ZAMOWIENIA
```

Dla oferty pięciu resetów zmień `--credits` na 5. Wydrukowany `key` (PSC-L-...) wysyłasz kupującemu mailem. Kupujący wkleja go do klienta. Pamiętaj, by nie udostępniać kodu innym klientom. Ponowna próba wydania kodu do identycznego `--order-ref` zostanie odrzucona i pokaże identyfikator już istniejącej licencji. System nie odzyskuje tekstu raz wygenerowanego kodu; przechowuj pierwotny kod lub jego wiadomość do kupującego w bezpiecznym prywatnym miejscu. Nie przechowujemy tu e-maila klienta, nie wysyłamy maili i nie łączymy się automatycznie z Allegro.

### Rozliczenie etapowe

`credits_remaining` to dostępne kredyty; `reserved_credits` to kredyty zablokowane tymczasowo; `spent_credits` to rozliczone kredyty. Przykład klucza z 1 kredytem:

| Etap | Dostępne | Rezerwacja | Zużyte |
|---|---:|---:|---:|
| Kod wydany | 1 | 0 | 0 |
| Diagnostyka | 1 | 0 | 0 |
| Wydano plan zapisu (live) | 0 | 1 | 0 |
| Zapis zweryfikowany przed restartem | 0 | 1 | 0 |
| Prawidłowy odczyt po restarcie | 0 | 0 | 1 |
| **Alternatywnie: zwolnienie po nieudanej operacji** | **1** | **0** | **0** |

Rezerwacja ogranicza równoczesne używanie klucza, ale nie jest trwałym zużyciem. Przy braku autoryzacji lub bez zmian nie ma rezerwacji. Po wydaniu rzeczywistych ramek nie zwalniamy kredytu automatycznie na podstawie deklaracji klienta o błędzie: ramki mogły już zadziałać albo zostać zachowane. Klient może wykonać ponowny odczyt `confirm` także po utracie raportu. Jeśli wynik jest negatywny, rezerwacja pozostaje, moderator/serwisant podejmuje decyzję. Nowa autoryzacja dla tego samego kodu i numeru seryjnego jest blokowana tak długo, jak istnieje wcześniejsza rezerwacja, żeby kupujący nie zablokował przez pomyłkę następnego kredytu.

### Lokalna administracja

```bash
python -m printer_license keys
python -m printer_license operations
python -m printer_license topup --license-id IDENTYFIKATOR_Z_KEYS --credits 5
python -m printer_license revoke --license-id IDENTYFIKATOR_Z_KEYS
```

Jeśli po analizie nieudanej operacji trzeba zwolnić rezerwację, przywracając ten sam kredyt:

```bash
python -m printer_license resolve --operation-id IDENTYFIKATOR_OPERACJI --decision release --reason "Potwierdzony nieudany reset"
```

Rozliczenie przez administratora po analizie rzeczywistego sukcesu:

```bash
python -m printer_license resolve --operation-id IDENTYFIKATOR_OPERACJI --decision settle --reason "Potwierdzenie serwisowe"
```

Przy planie jeszcze ważnym i braku raportu administrator musi zaczekać na raport lub wygaśnięcie zezwolenia. Zwolnienie/rozliczenie jest idempotentne i audytowane, nie można zwolnić operacji dwukrotnie. Po zwolnieniu klient może ponownie użyć tego samego kodu. Zezwolenie zakończone nie jest ponownie wydawane. Zwolnienie nie wymazuje już ujawnionych statycznych ramek; dlatego decyzja wymaga oceny.

Nie ma publicznego endpointu administracyjnego. Lista kluczy nie ujawnia tokenu ani jego skrótu. Lista operacji zawiera dane drukarki, więc nie publikuj jej.

### Protokół v2

| Endpoint | Zachowanie |
|---|---|
| GET /health | Stan API bez autoryzacji |
| GET /v2/balance | Dostępne, zarezerwowane i zużyte kredyty |
| POST /v2/prepare | Sprawdzenie klucza i tożsamości, wyłącznie ramki odczytu |
| POST /v2/authorize | Walidacja odczytów, atomowa rezerwacja 1 kredytu i wydanie ramek |
| POST /v2/report | Raport zapisu; sandbox sukces rozlicza, sandbox błąd zwalnia, live pozostaje w rezerwacji |
| POST /v2/verification_plan | Nowa, ograniczona czasowo sesja odczytu po restarcie live |
| POST /v2/finalize | Odczyt mapy i ST2 po restarcie; sukces rozlicza, niepowodzenie pozostawia rezerwację |
| POST /v2/operation | Podgląd stanu konkretnej operacji i rozliczenia |

Od v0.12.0 klucz PSC-D obsługuje odczyt fizyczny przez te same endpointy prepare i report w trybie diagnostic; authorize, potwierdzenie resetu i wydanie poleceń zapisu są dla niego niedostępne. Zobacz [diagnostyka](DIAGNOSTICS.md).

Wszystkie endpointy poza health przyjmują klucz w nagłówku Authorization Bearer. Do serwera nie są wysyłane adres IP drukarki ani SNMP community.

- Transakcja SQLite `BEGIN IMMEDIATE`, warunek salda > 0 i unikatowy wpis rezerwacji blokują powtórne obciążenie i ujemne saldo.
- Przygotowanie jest ważne 10 minut; zgoda na zapis 5 minut; sesja potwierdzenia po restarcie 10 minut. Ponowienie tego samego żądania w okresie ważności nie rezerwuje ponownie kredytu.
- Serwer weryfikuje pełną mapę, model, numer seryjny i stan ST2. Dane są jednak przesyłane przez klienta, nie podpisywane przez sprzęt. Nie pozwala to udowodnić fizycznego restartu, stanu absorbera ani wykluczyć sfałszowanego raportu.
- Przed autoryzacją i przed pierwszym zapisem klient ponownie sprawdza drukarkę i mapę. Każda zapisywana komórka jest odczytywana zwrotnie. Nie ma ślepego ponawiania fizycznego zapisu.
- Po utracie połączenia, przerwaniu lub `reported: false`, zachowaj ID i dziennik; użyj `operation`/ `confirm` zamiast ponownej autoryzacji.
- Kody oraz dane pozostają ważne po aktualizacji z v0.3.0. Przed aktualizacją zatrzymaj poprzedni serwer i zrób kopię bazy. Migracja schematu v1 → v2 zachowuje saldo oraz wcześniej naliczone operacje jako rozliczone historycznie (nie zwraca ich automatycznie). API v1 jest wyłączone, zaktualizuj klienta razem z serwerem.

## 5. Granice bezpieczeństwa / wdrożenia

To MVP do zaufanej sieci LAN. Nie wystawiaj bezpośrednio portu na internet. Przed publicznym wdrożeniem dodaj m.in. odpowiednią ochronę przed nadużyciami i limitowanie żądań per klient, monitoring, procedurę kopii, odtwarzania i rotacji certyfikatów, politykę prywatności/retencji oraz zintegrowane płatności i obsługę zwrotów. Do HTTPS można później użyć zarządzanego certyfikatu lub reverse proxy po odrębnej konfiguracji modelu zaufania.

SQLite i katalogi `license-state/`, `tls/`, `backups/`, `journals/` zawierają dane wrażliwe; nie dodawaj ich do Git. Ogranicz dostęp do konta serwera. Kopie bazy wykonuj mechanizmem SQLite backup API albo przy zatrzymanym serwerze. Konto aplikacji nie powinno być rootem. Docelowo można utworzyć usługę systemd uruchamianą na dedykowanym koncie z właściwym katalogiem roboczym i tą samą ścieżką bazy.

HTTPS zabezpiecza komunikację z serwerem, ale nie czyni statycznej komendy EEPROM niemożliwą do przechwycenia lub ponownego użycia przez właściciela klienta. Publiczny kod core i baza ReInkPy również pozostają dostępne. Licencjonowany przepływ nie jest kryptograficzną ochroną przed zmodyfikowanym klientem. Przed komercjalizacją zachowaj obowiązki AGPL i opracuj model produktu oparty na wygodzie, diagnostyce, obsłudze modeli oraz wsparciu, a nie założeniu, że protokół drukarki pozwala wymusić zakup kredytu.

## 6. Testy

```bash
python -m pip install '.[test]'
python -m unittest discover -s tests -v
```

Testy obejmują transakcje równoczesne, odrzucanie niepoprawnych kluczy, oddzielenie sandbox/live, wygaśnięcie zezwolenia, ponowienie autoryzacji, weryfikację ramek, raporty i przerwany zapis, rozliczenie po restarcie, jednoznaczne zwolnienie rezerwacji, migrację bazy i unikalny identyfikator zamówienia. Opcjonalny test TLS uruchamia rzeczywisty proces Uvicorn na lokalnym loopbacku z tymczasowym certyfikatem. Nie wymaga fizycznej drukarki. Rzeczywistej integracji dwóch komputerów w Twojej sieci ani zapisu poprzez licencjonowane API na rzeczywistym sprzęcie jeszcze nie zweryfikowano.
