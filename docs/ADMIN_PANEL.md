# Lokalny panel administratora (0.8.1)

Panel jest osobną aplikacją, nie częścią publicznego API klienta. Działa tylko na Ubuntu na adresie `http://127.0.0.1:8765`. Nie dodawać go do nginx ani przekierowywać portu 8765. Nie używać HTTP na adresie LAN. Dostęp do komputera Ubuntu nadal powinien być chroniony.

## Instalacja na już działającym serwerze

W katalogu repozytorium po pobraniu gałęzi zawierającej panel:

```bash
sudo bash deploy/install-admin.sh
```

Skrypt sprawdza istniejącą bazę, uruchamia jej kopię przez dotychczasową usługę backup, instaluje aplikację w osobnym środowisku `/opt/printer-license/admin-venv` i pyta o hasło (minimum 14 znaków). Nie zmienia domeny, nginx, istniejącego API, certyfikatów, flag LIVE ani bazy na nową. Baza pozostaje w `/var/lib/printer-license/licenses.sqlite3`.

Otwórz **http://127.0.0.1:8765** w przeglądarce na Ubuntu.

```bash
sudo systemctl status printer-license-admin.service
sudo journalctl -u printer-license-admin.service -n 50 --no-pager
```

## Obsługa

- **Przegląd**: liczba kluczy oraz dostępnych, rozliczonych i zarezerwowanych użyć (łącznie LIVE i sandbox).
- **Licencje**: wystawianie kodów LIVE i sandbox, wyszukiwanie po numerze zamówienia/etykiecie/ID, doładowanie i dezaktywacja w szczegółach licencji. Wyszukiwanie i listy są stronicowane. Pole zamówienia opcjonalne, ale zalecane dla sprzedaży; jest unikalne. Etykieta i numer zamówienia są zgodnie z dotychczasowym API tekstem ASCII.
- Po wygenerowaniu kod jest widoczny **tylko w odpowiedzi na wystawienie**. Skopiuj go przed odświeżeniem strony. Baza przechowuje tylko skrót. W przypadku utraty kodu należy zweryfikować zamówienie, zdezaktywować stary kod i ręcznie wystawić nowy z odrębnym identyfikatorem zamówienia. Nie generuj kolejnego w ciemno.
- **Operacje**: wyszukiwanie i historia prób, model i numer seryjny, tryb, wynik oraz stan rozliczenia.
- **Reklamacje**: operacje z nierozliczoną rezerwacją. Najpierw zweryfikuj, czy reset został rzeczywiście wykonany, i dopiero później zdecyduj o zwrocie lub rozliczeniu. Panel wykorzystuje reguły istniejącego serwisu — nie zwalnia automatycznie rezerwacji i nie zwolni aktywnego planu LIVE przed raportem/wygaśnięciem. Dezaktywacja licencji nie usuwa jej historii ani rezerwacji.
- **Wyloguj** po zakończeniu pracy. Sesje wygasają po 30 minutach bezczynności lub po 8 godzinach; reset usługi unieważnia wszystkie sesje. Każdy formularz ma jednorazowy token; przy otwarciu wielu kart może być konieczne odświeżenie starego formularza.

Zmiana hasła:

```bash
sudo /opt/printer-license/admin-venv/bin/python -m printer_license.admin set-password --auth-file /etc/printer-license/admin.json
sudo systemctl restart printer-license-admin.service
```

Panel ma jeden lokalny rachunek administratora; nie implementuje wieloużytkownikowych ról ani automatycznego pobierania zamówień z Allegro. Hasło jest haszowane przez scrypt, dostarczane procesowi w systemd LoadCredential. Brak publicznego nasłuchiwania jest kluczowy — panel nie jest przeznaczony do wystawienia na zewnątrz. Zabezpiecz komputer i istniejące kopie bazy. Polecenia CLI `sudo printer-license-admin ...` nadal działają.

Aktualizacja: pobierz nowszą wersję i uruchom ponownie instalator panelu. Dotychczasowe hasło zostaje zachowane. Usunięcie/wyłączenie tylko panelu: `sudo systemctl disable --now printer-license-admin.service` (baza i API pozostają nienaruszone).
