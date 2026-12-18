# Diagnostyka fizycznej drukarki bez resetu (v0.12.1)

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
Historia udanych odczytów i rozpoczętych prób znajduje się w Operacjach;
w razie braku presetu serwer odrzuci żądanie przed utworzeniem planu.

Alternatywnie na Ubuntu:

```bash
sudo printer-license-admin issue --kind diagnostic --credits 0 --label sprawdzenie
```

## Klient

Wymaga wersji GUI co najmniej 0.12.0. Uruchom normalnie na Windows:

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

Klucze mają osobny prefiks i flagę uprawnień w SQLite (schemat 4).
Reset z kluczem diagnostycznym jest zabroniony również przy bezpośrednim
wywołaniu API. Serwer odmawia autoryzacji ramek zapisu i raportów resetu,
a klient waliduje, że pobrane ramki mają wyłącznie kod odczytu. Nie ma
rezerwacji kredytów ani modyfikacji katalogu zgodności. Komunikacja z
serwerem wymaga HTTPS. Istniejące ograniczenia bezpieczeństwa dla kodów
LIVE i sandbox pozostają bez zmian. Dane zgłoszone przez klienta nie
stanowią kryptograficznej atestacji sprzętu.

Aktualizacja serwera i panelu:
`sudo bash deploy/upgrade-catalog.sh` (najpierw zakończ wszystkie
nierozliczone operacje). Skrypt tworzy kopię bazy i migruje schemat 2/3
do 4. Zaktualizuj również kod klienta Windows; starszy GUI nie obsłuży
prefiksu PSC-D. Konfiguracja Cloudflare i publicznych ścieżek API nie
wymaga zmian — wykorzystane są istniejące prepare i report.
