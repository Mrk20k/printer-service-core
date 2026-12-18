# Serwer licencyjny — wdrożenie v0.7.0 (Ubuntu / Debian)

To pakiet wdrożeniowy istniejącego API v2. Nie zmieniono protokołu klienta ani zasad
rozliczania rezerwacji. Pierwsze uruchomienie lokalne, potem publiczna domena.
Nie uruchamiaj sprzedaży, zanim nie przejdziesz testów odbiorczych na docelowym serwerze.

## Architektura

```text
Klient (Windows) -- HTTPS --> nginx (443 publiczne / 8443 LAN)
                                  |
                               AF_UNIX (/run/printer-license.sock)
                                  |
                           FastAPI/Uvicorn w systemd
                                  |
                            SQLite, /var/lib/printer-license
                                  |
                        lokalne kopie sprawdzane co noc

Administrator -- SSH / konsola --> sudo printer-license-admin
```

API nie ma nasłuchującego portu TCP. Publiczne są wyłącznie określone endpointy
API v2, nie administracja, źródła, pliki bazy i profile. Produkcyjne klucze
wymagają HTTPS. Nginx ogranicza częstotliwość żądań po rzeczywistym IP połączenia
oraz łączną liczbę połączeń; aplikacja ogranicza do 120 nowych planów na klucz
w ciągu ruchomej godziny (ponowienia istniejącego planu nie są liczone).
To podstawowa ochrona, nie ochrona przed dużym DDoS ani audyt bezpieczeństwa.
Proces usługi nie jest rootem, a jego pliki wykonywalne są własnością roota.

## 1. Instalacja na komputerze Ubuntu

Wymagany system z systemd, Python >=3.11, nginx uruchamiany jako root z workerami
`www-data`. Instrukcja zakłada osobny host, nie istniejącą złożoną instalację
nginx. Przejrzyj skrypty przed uruchomieniem z sudo.

```bash
sudo apt update
sudo apt install git python3 python3-venv nginx openssl curl iproute2 certbot
python3 --version
hostname -I
ip -4 addr show
```

Zatrzymaj poprzedni testowy proces serwera Ctrl+C (port 8080).
Nie uruchamiaj ponownie starej usługi po migracji — dwie kopie bazy rozliczałyby
kredyty niezależnie.

W katalogu istniejącego repozytorium (z gałęzią zawierającą v0.7.0):
```bash
git fetch origin
git switch feature/production-server
git pull --ff-only
```

Po scaleniu PR zamiast gałęzi feature użyj `main`.

Dla przykładowego IP serwera `192.168.10.20` i sieci `192.168.10.0/24`,
**po sprawdzeniu poprawnej maski podsieci**, zainstaluj serwer:

```bash
sudo bash deploy/install.sh --lan-ip 192.168.10.20 --lan-cidr 192.168.10.0/24 \
  --import-db "$PWD/license-state/licenses.sqlite3"
```

Jeśli chcesz nową pustą bazę, pomiń `--import-db`. Nie kopiuj ręcznie
aktywnej SQLite; skrypt używa API backup, sprawdza integralność i importuje
do osobnej ścieżki bez nadpisywania. Wszystkie istniejące klucze i rezerwacje
zachowują stan. Na pierwszej instalacji klucze LIVE nie dostają poleceń zapisu.

Instalator tworzy konto `printer-license`, własny venv w /opt, prywatne
gniazdo systemd, konfigurację nginx tylko na wskazanym IP/8443, lokalny
certyfikat i CA, usługę kopii oraz timer. Nie zmienia zapory ani routera.
Nie nadpisuje istniejącej bazy ani wdrożenia. Jeśli przerwie się na którymś
etapie, **nie usuwaj bazy w ciemno** — sprawdź komunikat i status usług;
zachowaj kopię oraz stan /etc/printer-license. Skrypt jest instalatorem
pierwszego wdrożenia, a nie aktualizatorem.

### Sprawdzenie stanu
```bash
sudo systemctl status printer-license.service printer-license.socket nginx --no-pager
sudo journalctl -u printer-license.service -n 50 --no-pager
sudo ss -lntp
sudo curl --cacert /usr/local/share/printer-license/lan-ca.crt \
  https://192.168.10.20:8443/health
sudo systemctl list-timers printer-license-backup.timer
sudo printer-license-admin keys
```

Oczekiwane health: `{"status":"ok","api_version":2}`. Uvicorn nie powinien
mieć portu TCP 8080/8443; nginx nasłuchuje na wybranym IP:8443.
Pakiet nginx może mieć domyślną stronę HTTP na porcie 80: sprawdź konfigurację
innych usług przed jej wyłączeniem. Nie przekierowuj 8443 ani starego 8080 na routerze.

Jeżeli używasz UFW, zezwól tylko na 8443/tcp z właściwej podsieci, np.
`sudo ufw allow from 192.168.10.0/24 to any port 8443 proto tcp`.
Przed jakimikolwiek zmianami zapory zapewnij sobie działający dostęp do SSH
lub konsoli fizycznej. Nie wyłączaj całej zapory.

## 2. Windows — test szyfrowanej komunikacji

Skopiuj **wyłącznie publiczny certyfikat CA**
`/usr/local/share/printer-license/lan-ca.crt` z Ubuntu na Windows przez
zaufany kanał. Porównaj odcisk SHA-256 po obu stronach:
```bash
sha256sum /usr/local/share/printer-license/lan-ca.crt
```

```powershell
Get-FileHash .\lan-ca.crt -Algorithm SHA256
py -3 -m printer_license.gui --server https://192.168.10.20:8443 --ca-file .\lan-ca.crt --sandbox
```

Wczytaj testowy klucz i wykonaj reset symulatora. Nie dodawaj
`--insecure-sandbox` (to HTTPS). Nigdy nie przesyłaj plików `*.key`.

### Klucze, sprzedaż i obsługa lokalna

```bash
sudo printer-license-admin issue --kind sandbox --credits 5 --label test-https
sudo printer-license-admin keys
sudo printer-license-admin operations
# Po przejściu testów: jednorazowe wydanie kodu przypisanego do zamówienia
sudo printer-license-admin issue --kind live --credits 1 --order-ref allegro:NUMER_ZAMOWIENIA
```

Kod jest wypisywany tylko raz. Prześlij go kupującemu wyłącznie po potwierdzeniu
płatności i zachowaj bezpiecznie; nigdy nie zapisuj go w Git ani nie wklejaj na czat.
Kolejna próba wydania kodu do tego samego zamówienia jest odrzucana.
Wyłącznie administrator może doładować, unieważnić lub rozstrzygnąć
nierozliczoną operację. Przykładowe polecenia:

```bash
sudo printer-license-admin topup --license-id ID --credits 1
sudo printer-license-admin revoke --license-id ID
sudo printer-license-admin resolve --operation-id ID --decision release --reason "Verified failed reset"
```

Nie zwalniaj rezerwacji tylko dlatego, że wynik nie dotarł. Najpierw sprawdź
stan faktyczny i ślady operacji. Po wydaniu ramek serwer rezerwuje użycie,
nie rozlicza go do potwierdzenia po restarcie fizycznej drukarki. Utrata
raportu utrzymuje rezerwację do weryfikacji.

### Włączanie LIVE

Po pozytywnych testach sandbox i sprawdzeniu działania TLS:
```bash
printf '%s\n' 'PRINTER_LICENSE_FLAGS=--enable-live' | sudo tee /etc/printer-license/server.env
sudo systemctl restart printer-license.service
sudo systemctl status printer-license.service --no-pager
```

Z kluczem LIVE uruchom GUI bez `--sandbox`, pozostaw HTTPS i CA.
Włączenie LIVE nie oznacza potwierdzenia fizycznego USB czy wszystkich modeli.
Na tym etapie jedynie L3160 jest dopuszczona do live; przed resetem wymień absorber.
Do wyłączenia LIVE ustaw pustą wartość flagi i zrestartuj usługę.

## 3. Po zakupie domeny — publiczne HTTPS

Najpierw sprawdź, czy router posiada publicznie osiągalny IPv4. Jeśli operator
stosuje CGNAT albo blokuje porty, samo przekierowanie portów nie wystarczy;
uzgodnij publiczny IP lub osobny, zabezpieczony tunel/reverse proxy.
Ta instrukcja obejmuje klasyczny wariant z publicznym IP i bezpośrednim DNS.

1. Wybierz subdomenę, np. `licencje.twojadomena.pl`.
2. Skonfiguruj rekord A na publiczny adres routera. Nie dodawaj błędnego AAAA;
   IPv6 wymaga osobnej konfiguracji nasłuchu i zapory.
3. Zarezerwuj stały IP Ubuntu w DHCP. Przekieruj tylko TCP 80 i 443 na nginx
   (80 służy wyłącznie ACME; API nie jest na HTTP). Otwórz te porty w zaporze
   po sprawdzeniu innych vhostów. Nie przekierowuj SSH, bazy, 8080 ani 8443.
4. Uruchom (podstaw swoją domenę i e-mail):
```bash
sudo bash deploy/enable-public.sh licencje.twojadomena.pl kontakt@twojadomena.pl
sudo certbot renew --dry-run
sudo systemctl status certbot.timer --no-pager
```

Certbot wystawi publiczny certyfikat, zainstaluje automatyczne odnawianie
i przeładowanie nginx. Wyłącznie poprawna walidacja certyfikatu pozwala
klientowi łączyć się jako LIVE. Jeżeli wystawienie się nie uda, wstrzymaj
dalsze kroki i sprawdź DNS, dostępność z zewnątrz oraz logi certbota.

Z **innej sieci** (np. mobilnej) sprawdź:
```powershell
Invoke-RestMethod https://licencje.twojadomena.pl/health
py -3 -m printer_license.gui --server https://licencje.twojadomena.pl --sandbox
```

Publiczny klient korzysta ze standardowej listy zaufanych CA, nie potrzebuje
lokalnego certyfikatu. W przyszłym EXE ustawimy ten stały URL. Jeśli adres
publiczny jest dynamiczny, zapewnij aktualizację DNS. Nie wpisuj domeny
do programu przed jej zakupem i sprawdzeniem.

## 4. Kopie, kontrola stanu i odzyskiwanie

Kopie powstają w /var/lib/printer-license-backups, dostępne tylko rootowi.
Timer każdego dnia około 03:15 uruchamia SQLite online backup, wykonuje
integrity_check oraz foreign_key_check. Przechowywane są kopie z 30 dni.
Zwolnienie miejsca odbywa się dopiero po utworzeniu nowej poprawnej kopii.

```bash
sudo systemctl start printer-license-backup.service
sudo journalctl -u printer-license-backup.service -n 20 --no-pager
sudo ls -lh /var/lib/printer-license-backups
sudo /opt/printer-license/venv/bin/python -m printer_license.backup verify /var/lib/printer-license-backups/NAZWA.sqlite3
```

Kopia na tym samym dysku nie jest ochroną przed awarią dysku, pożarem ani
kradzieżą. Regularnie eksportuj kopię do zaszyfrowanego zewnętrznego magazynu
i sprawdzaj odzyskiwanie na osobnej, niepublicznej instancji. Chronić trzeba
również klucze lokalnego CA i konfigurację, nie kopiować ich do repozytorium.
Dzienniki nginx nie rejestrują celowo treści żądań czy nagłówków autoryzacji;
dzienniki błędów mogą zawierać metadane żądań, ogranicz ich dostęp i retencję.

**Odtwarzanie:** zatrzymaj zarówno usługę, jak i gniazdo, aby nginx nie
uruchomił API w czasie podmiany. Sprawdź najnowszą kopię, zachowaj osobną
kopię aktualnego stanu i wszelkie pliki SQLite journal/WAL/SHM. Nie usuwaj
ani nie zastępuj bazy, jeśli występują nierozliczone operacje; cofnięcie
bazy może przywrócić wykorzystane kredyty i utracić późniejsze zamówienia.
Odtworzenie wymaga ręcznego uzgodnienia z zamówieniami i dziennikami.
Skrypt snapshot celowo odmawia nadpisania pliku docelowego.

**Aktualizacja:** wykonaj backup, zatrzymaj `printer-license.socket` i
`printer-license.service`, przetestuj nowe wydanie i zainstaluj je do
root-owned venv. Nie uruchamiaj ponownie instalatora pierwszego wdrożenia.
Zachowaj listę pakietów z /opt/printer-license/installed-versions.txt
oraz poprzednią wersję kodu; po aktualizacji sprawdź health, saldo testowe
i stan operacji, potem wznowisz sprzedaż.

## 5. Co jeszcze przed sprzedażą

- Test realnego wdrożenia systemd/nginx na Twoim Ubuntu, certyfikatu,
  odzyskania bazy i połączenia HTTPS z Windows; test z internetu.
- Test L3160 przez licencjonowany przepływ z fizycznie wymienionym absorberem.
- Monitoring dostępności, alert o błędach kopii i wolnym miejscu, procedura
  aktualizacji bezpieczeństwa systemu, rotacji certyfikatów i off-site backupu.
- Ocena obciążenia i bezpieczeństwa (limity nie zatrzymają dużego DDoS),
  polityka przechowywania identyfikatorów drukarki i obsługi zamówień.
- Nie obiecujemy niezłamanego DRM: klient może obserwować statyczne ramki,
  sprzęt nie podpisuje raportów. Publiczny core i profile są na AGPL.
- Automatyczna integracja Allegro/mail, panel administracyjny oraz klient EXE
  pozostają oddzielnymi zadaniami.
