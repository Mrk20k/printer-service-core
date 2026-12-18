# Diagnostyka fizycznej drukarki bez resetu (v0.13.0)

Kod diagnostyczny PSC-D umożliwia sprawdzenie komunikacji i odczytu pamięci resetu
na fizycznej drukarce przez USB lub Wi-Fi. Nie jest kodem sprzedażowym,
symulatorem PSC-S ani kodem testu fizycznego PSC-L.

## Administrator

W lokalnym panelu Licencje wybierz **Wystaw klucz diagnostyczny**,
opcjonalnie wpisz etykietę i wygeneruj kod. Skopiuj go przed odświeżeniem.
Możesz wysłać go klientowi w celu sprawdzenia kompatybilności. Kod jest
wielorazowy aż do ręcznej dezaktywacji; nie ma użyć resetu ani zamówienia
Allegro. Nie można go doładować ani zwrócić. Obowiązuje limit nowych planów
odczytu do 120 na godzinę na klucz (lub niższy limit konfiguracyjny).
Historia udanych odczytów i rozpoczętych prób znajduje się w Operacjach.
Od v0.13.0 oddzielna zakładka Diagnostyka zapisuje również błędy przed utworzeniem planu.

Alternatywnie na Ubuntu:

```bash
sudo printer-license-admin issue --kind diagnostic --credits 0 --label sprawdzenie
```

## Klient

Wymaga wersji GUI 0.13.0 do przesyłania raportów niepowodzeń. Uruchom normalnie na Windows:

```powershell
py -3 -m printer_license.gui --server https://api.papersreset.pl
```

Wklej kod PSC-D i wybierz **Wczytaj**. Automatyczne wykrywanie wybiera
jednoznaczną drukarkę lub umożliwia wybór jej z listy. Program pobiera
jedynie ramki odczytu odpowiadające istniejącemu presetowi, odczytuje
wszystkie komórki objęte jego mapą i status ST2, potwierdza numer seryjny
oraz raportuje wynik. Przycisk zmienia nazwę na „Sprawdź ponownie”.
Nie pojawia się potwierdzenie wymiany absorbera i nie następuje reset.
Nie ma konieczności wymiany absorbera na potrzeby samego odczytu.

CLI (jeśli potrzebny) przyjmuje klucz w ukrytym polu promptu:

```powershell
py -3 -m printer_license.client diagnose --server https://api.papersreset.pl --transport usb --model L3160
```

Wynik informuje, czy odczyt potwierdzono, czy profil był przetestowany i
dopuszczony do sprzedaży, ile komórek różni się od wartości docelowych
oraz jaki jest aktualny stan urządzenia. Nie oznacza to procentowego
zapełnienia absorbera. Poprawny odczyt nie jest dowodem możliwości
zapisu ani gwarancją usunięcia blokady — w szczególności nie zmienia
statusu „Dodana”/„Testowana” na „Przetestowana”. Profil bez odpowiedniej
mapy lub wymagający przeglądu nie zostanie udostępniony nawet do odczytu.

### Format numeru seryjnego L3160

Od serwera v0.12.1 program rozpoznaje zaobserwowany na L3160 wariant SN: pierwsze osiem znaków ASCII kodowanych szesnastkowo, następnie dwie cyfry zapisane dosłownie; ST2 zwraca cały dziesięcioznakowy numer ASCII. Porównanie sprawdza wszystkie znaki i nie stosuje tej reguły do innych modeli. Brak lub inny numer nadal blokuje wynik diagnostyki i potwierdzenie resetu. Nie zmieniono kluczy, profili ani schematu bazy.

## Ograniczenia serwera

Klucze mają osobny prefiks i flagę uprawnień w SQLite (schemat 5).
Reset z kluczem diagnostycznym jest zabroniony również przy bezpośrednim
wywołaniu API. Serwer odmawia autoryzacji ramek zapisu i raportów resetu,
a klient waliduje, że pobrane ramki mają wyłącznie kod odczytu. Nie ma
rezerwacji kredytów ani modyfikacji katalogu zgodności. Komunikacja z
serwerem wymaga HTTPS. Istniejące ograniczenia bezpieczeństwa dla kodów
LIVE i sandbox pozostają bez zmian. Dane zgłoszone przez klienta nie
stanowią kryptograficznej atestacji sprzętu.

Aktualizacja serwera i panelu:
`sudo bash deploy/upgrade-catalog.sh` (najpierw zakończ wszystkie
nierozliczone operacje). Skrypt tworzy kopię bazy i migruje schemat 2/3/4
do 5. Zaktualizuj również kod klienta Windows; starszy GUI może nie wysyłać raportów niepowodzeń. Konfiguracja Cloudflare i publicznych ścieżek API nie
wymaga zmian — wykorzystane są istniejące prepare i report.

## Raporty niepowodzeń (v0.13.0)

Panel lokalny: http://127.0.0.1:8765/diagnostics. Filtruj po modelu, seryjnym,
ID licencji lub etapie. Rozwiń „Dane”, aby skopiować JSON z rzeczywiście
odebranymi odpowiedziami w HEX. Zdarzenie zawiera wersję klienta, transport,
etap i rodzaj problemu, status HTTP (jeżeli dotyczy), rozpoznaną tożsamość
i ID istniejącej operacji. Raport powstaje także bez operacji: brak urządzenia
lub profilu, awaria transportu, nieprawidłowa odpowiedź albo prawidłowy odczyt
bez dostępnego resetu. Stan błędu drukarki również trafia do raportu.

- Diagnostyka wyłącznie czyta. Bez presetu wysyła co najwyżej zwykłe zapytanie
  o status ST2 po identyfikacji Epson, nie zgaduje adresów EEPROM.
- Podczas skanowania Wi-Fi zapisuje tylko identyfikatory zawierające oznaczenie
  EPSON. Brak odpowiedzi to pusta lista, nie zmyślone dane.
- Próbki ograniczone do 1024 B każda, 8000 B łącznie, 68 próbek. Pole
  `length` oznacza rzeczywistą długość; `omitted` liczbę pominiętych próbek.
  Znane pole informacji o zadaniu ST2 (0x19) jest maskowane, podobnie pełne
  ciągi przypominające klucz licencyjny. Nie wysyłamy żądań, ramek zapisu,
  adresów IP ani lokalnych ścieżek jako metadanych. Nieznane odpowiedzi
  firmware mogą zawierać dodatkowe dane — traktuj je jako poufne.
- Raporty dostępne tylko po lokalnym zalogowaniu administratora, nie przez
  publiczny GET. Idempotentne przy ponowieniu. Wymagają aktywnego PSC-D,
  nie zmieniają kredytów, rezerwacji ani statusu katalogu. Limit 120 nowych
  raportów na godzinę na kod. W razie problemu z API klient odkłada JSON
  do `diagnostic-outbox` w katalogu dzienników (bez klucza) i ponawia na tym
  samym serwerze po użyciu tego samego kodu; usuwa dopiero po potwierdzeniu.
- Brak sieci przy pierwszej walidacji nie pozwala potwierdzić ważności kodu;
  wtedy automatyczna diagnostyka nie rusza. Nie da się uzyskać danych z braku
  odpowiedzi. Starszy klient nie zbiera nowych raportów. Raport dostarczony
  przez klienta nie jest dowodem sprzętowym ani podstawą automatycznego
  oznaczenia modelu jako Przetestowana.
- Przed wysłaniem kodu diagnostycznego poinformuj odbiorcę o celu zbierania
  danych, w tym numeru seryjnego. Raporty są trwałe i wchodzą do kopii SQLite;
  politykę retencji i usuwania danych należy ustalić przed publiczną sprzedażą.
