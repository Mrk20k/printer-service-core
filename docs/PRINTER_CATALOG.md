# Katalog drukarek (0.12.0)

Panel dostępny wyłącznie lokalnie: http://127.0.0.1:8765/printers.
Zakładka pokazuje świadomie dodane modele, a nie wszystkie potencjalne profile ReInkPy.
Podpowiedzi przy dodawaniu pochodzą z profili kandydackich na serwerze;
sama obecność w podpowiedziach nie potwierdza zgodności.

| Status | Znaczenie |
|---|---|
| Dodana | Model w katalogu z niepotwierdzonym aktualnym presetem. |
| Testowana | Wydano dedykowany jednorazowy kod przypisany do modelu, numeru seryjnego, firmware i fingerprintu profilu. |
| Przetestowana | Pełny raport zmiany EEPROM oraz zgodny ponowny odczyt i status po restarcie w kontrolowanym teście. |

Jeżeli administrator zmieni preset resetu na serwerze, model bez aktualnego potwierdzenia wróci do statusu „Dodana”; historia wcześniejszych testów pozostaje.

Oddzielna kolumna **Dostęp dla klientów** informuje, czy aktualny profil jest dopuszczony do używania ze zwykłymi kodami LIVE. Po pierwszym udanym teście status zmienia się automatycznie, lecz udostępnienie klientom wymaga kliknięcia **Dopuść do sprzedaży**. Wstępnie jedynym dopuszczonym modelem pozostaje L3160, z przypiętym dotychczasowym fingerprintem i adnotacją o laboratoryjnym potwierdzeniu trwałego zapisu, nie o potwierdzonym skasowaniu rzeczywistej blokady.

Kod diagnostyczny PSC-D sprawdza sam odczyt na fizycznej drukarce i nigdy nie zmienia statusu modelu na Przetestowana. Zobacz [diagnostykę bez resetu](DIAGNOSTICS.md).

## Dodawanie i testowanie

1. Wpisz model (np. L3150) w katalogu i opcjonalnie dodaj notatkę. Jeżeli istnieje jednoznaczny wspierany preset serwera, zobaczysz „Profil dostępny”. Jeżeli go nie ma lub wymaga dodatkowego przeglądu, nie można rozpocząć resetu. Nie wpisuj własnych adresów EEPROM z niezweryfikowanego źródła.
2. Przygotuj fizyczną drukarkę: wykonaj serwis/wymianę absorbera. Nie wywołuj rzeczywistego przepełnienia.
3. Ustal dokładną tożsamość narzędziem odczytowym (bez zapisu), np. `py -3 -m printer_core identify --transport usb` lub `py -3 -m printer_core identify --transport snmp --ip ADRES_IP`.
4. Kliknij **Rozpocznij test**, podaj dokładny numer seryjny i firmware (pole puste, jeśli urządzenie go nie zwraca). Wystawiony klucz PSC-L jest ważny wyłącznie dla tej tożsamości i wersji presetu. Skopiuj go; tekst klucza nie jest odzyskiwalny później. Nie sprzedawaj kodów testowych. Nie można ich doładować ani zgłosić ich jako zwrot zamówienia.
5. Otwórz klienta v0.10+ w trybie LIVE na publicznym HTTPS. Wklej kod, wybierz wykrytą drukarkę i wykonaj reset dopiero po serwisie absorbera. Wykonaj restart i potwierdź wynik zgodnie z instrukcjami GUI.
6. Odśwież katalog. Status zmieni się na „Przetestowana” tylko po pełnym raporcie autoryzowanych zmian, zgodnym ponownym odczycie docelowej mapy, statusie idle bez błędu i zgodnym numerze seryjnym po potwierdzonym restarcie. Operacja i historia zostaną zapisane atomowo z rozliczeniem użycia. Sam odczyt, brak zmian, sandbox, błąd, ręczne rozliczenie czy brak pełnego raportu nie potwierdzają nowego modelu.
7. Sprawdź działanie urządzenia i dopiero wtedy włącz dostęp dla klientów. Firmware jest sprawdzany dokładnie tak, jak odczytano go w teście. Jeżeli wartość była nieznana, serwer nie potrafi rozróżnić faktycznych wersji ukrytych pod brakiem identyfikacji. Jedna sztuka nie dowodzi zgodności wszystkich rewizji ani restartu kryptograficznie; raport pochodzi z klienta.
8. W razie problemu anuluj test albo rozpatrz rezerwację w „Nieudanych resetach”. Nie ponawiaj zapisu bez sprawdzenia urządzenia. Anulowanie blokuje nowe autoryzacje, lecz już wydanych poleceń nie da się cofnąć. Potwierdzenie istniejącej operacji nadal umożliwia poprawne rozliczenie. Przy zmienionym presecie najpierw użyj „Wstrzymaj obsługę”, rozpocznij nowy test i ponownie dopuść zgodność.

Profile resetu nadal znajdują się w serwerowym repozytorium TOML. Panel rejestruje zgodność i historię, nie stanowi edytora map EEPROM. Nowy zgodny preset można zainstalować na serwerze bez zmiany formatu API v2; nowy transport lub niewspierany interfejs USB może wymagać aktualizacji klienta.

## Aktualizacja działającego Ubuntu

Zaktualizuj źródła do v0.12.0. Zakończ wszystkie rozpoczęte resety, sprawdź zakładkę „Nieudane resety”, a następnie uruchom w katalogu repozytorium:

```bash
sudo bash deploy/upgrade-catalog.sh
```

Skrypt wymaga już zainstalowanego serwera i panelu, sprawdza brak nierozliczonych rezerwacji, zatrzymuje socket oraz obie aplikacje, zapisuje i weryfikuje pełną kopię SQLite (wypisuje jej ścieżkę), instaluje nowy serwer, migruje schemat 2, 3 lub 4 → 5 i aktualizuje panel. Nie modyfikuje nginx, Cloudflare, certyfikatów, hasła panelu, flagi LIVE ani dotychczasowych sald. Nie wywołuje żadnego resetu drukarki. Podczas aktualizacji nie wydawaj licencji przez CLI. W razie błędu nie przywracaj automatycznie bazy — sprawdź usługę i zachowaj kopię oraz stan po migracji. Stare procesy nie obsługują schematu 5.

Po aktualizacji otwórz lokalny panel, sprawdź istniejące klucze i reklamacje oraz L3160. Zweryfikuj publiczne API:

```bash
curl -fsS https://api.papersreset.pl/health
```

Kopia bazy zawiera katalog, historię pilotów i potwierdzeń; nie zawiera jawnych kluczy licencji. Panel nie jest routowany przez publiczne API.
