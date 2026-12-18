# Lokalny panel administratora (0.12.0)

Panel jest osobną aplikacją, nie częścią publicznego API klienta. Działa tylko na Ubuntu na adresie `http://127.0.0.1:8765`. Nie dodawać go do nginx ani przekierowywać portu 8765. Nie używać HTTP na adresie LAN. Dostęp do komputera Ubuntu nadal powinien być chroniony.

## Instalacja na już działającym serwerze

Nowy panel wymaga schematu 5. Jeżeli aktualizujesz istniejący serwer z wersji 0.12.1 lub wcześniejszej, użyj najpierw [procedury migracji katalogu](PRINTER_CATALOG.md). Jeśli serwer jest już w schemacie 5, instalacja panelu:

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
- **Drukarki**: [katalog modeli, testy fizyczne oraz automatyczna weryfikacja](PRINTER_CATALOG.md).
- **Klucze diagnostyczne**: sekcja „Wystaw klucz diagnostyczny” w Licencjach. [Tylko odczyt fizycznej drukarki](DIAGNOSTICS.md), bez użyć resetu.
- **Operacje**: wyszukiwanie i historia prób, model i numer seryjny, tryb, wynik oraz stan rozliczenia.
- **Reklamacje**: ręcznie rejestrowane zwroty licencji. W zakładce Licencje wybierz Szczegóły, następnie Zgłoś zwrot, podaj powód i potwierdź. Zgłoszenie otrzymuje status Niezrealizowana; po obsłużeniu zwrotu środków (np. w Allegro) wybierz Rozpatrz zwrot i potwierdź status Zrealizowana. Zwrot pieniędzy **nie jest wykonywany automatycznie** i panel nie łączy się z Allegro. Jeden zwrot na licencję; historia zakończonych zgłoszeń pozostaje dostępna.
- **Nieudane resety**: próby resetowania nieudane lub jeszcze niepotwierdzone z nierozliczoną rezerwacją. Pełna historia prób (także już rozliczonych) pozostaje w Operacjach. Najpierw zweryfikuj, czy reset został rzeczywiście wykonany, i dopiero później zdecyduj o zwrocie lub rozliczeniu. Panel wykorzystuje reguły istniejącego serwisu — nie zwalnia automatycznie rezerwacji i nie zwolni aktywnego planu LIVE przed raportem/wygaśnięciem. Dezaktywacja licencji nie usuwa jej historii ani rezerwacji.
- **Wyloguj** po zakończeniu pracy. Sesje wygasają po 30 minutach bezczynności lub po 8 godzinach; reset usługi unieważnia wszystkie sesje. Każdy formularz ma jednorazowy token; przy otwarciu wielu kart może być konieczne odświeżenie starego formularza.

### Statusy licencji i zwrotów

| Status licencji | Reguła |
|---|---|
| Aktywna | Nie została zablokowana ani zwrócona, ma dostępne użycia lub nierozliczoną rezerwację. |
| Zrealizowana | Nie została zablokowana ani zwrócona, ma zero dostępnych użyć i żadnych nierozliczonych rezerwacji. Doładowanie przywraca status Aktywna. |
| Zwrot | Zapisano ręczne zgłoszenie zwrotu, niezależnie od statusu jego obsługi. |
| Nieaktywna | Licencja została ręcznie dezaktywowana i nie jest objęta zwrotem. |

Po zgłoszeniu zwrotu panel blokuje nowe autoryzacje kodu, używając dotychczasowej flagi aktywności API. Kredyty i historia nie są usuwane, nie następuje zwrot użycia ani automatyczna wypłata pieniędzy. Już wydanych poleceń resetu nie można odwołać; ich raporty, weryfikacja i rezerwacje pozostają rozliczane oddzielnie. Zrealizowanie reklamacji nie odblokowuje kodu. Status zwrotu jest niezależny od liczby zużytych użyć.

Przy aktualizacji panelu powstaje dodatkowa tabela `admin_returns` w istniejącej bazie SQLite. Od v0.13.0 wymagany jest schemat 5 serwera; migracja katalogu zachowuje istniejące licencje, kredyty i zwroty. Standardowa kopia SQLite obejmuje również zgłoszenia i ich statusy. Nie zmieniaj ręcznie flag licencji w bazie.

Zmiana hasła:

```bash
sudo /opt/printer-license/admin-venv/bin/python -m printer_license.admin set-password --auth-file /etc/printer-license/admin.json
sudo systemctl restart printer-license-admin.service
```

Panel ma jeden lokalny rachunek administratora; nie implementuje wieloużytkownikowych ról ani automatycznego pobierania zamówień z Allegro. Hasło jest haszowane przez scrypt, dostarczane procesowi w systemd LoadCredential. Brak publicznego nasłuchiwania jest kluczowy — panel nie jest przeznaczony do wystawienia na zewnątrz. Zabezpiecz komputer i istniejące kopie bazy. Polecenia CLI `sudo printer-license-admin ...` nadal działają.

Aktualizacja ze schematu 2, 3 lub 4: użyj procedury z [katalogu drukarek](PRINTER_CATALOG.md). Przy zgodnym schemacie pobierz nowszą wersję i uruchom ponownie instalator panelu. Dotychczasowe hasło zostaje zachowane. Usunięcie/wyłączenie tylko panelu: `sudo systemctl disable --now printer-license-admin.service` (baza i API pozostają nienaruszone).

Zakładka **Diagnostyka** (v0.13.0) pokazuje raporty nieudanych lub niepełnych odczytów PSC-D, niezależnie od historii resetów. Szczegóły: [diagnostyka](DIAGNOSTICS.md).
