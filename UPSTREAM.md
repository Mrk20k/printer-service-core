# Źródła i licencja prototypu

- ReInkPy, Daniel Gerber i współtwórcy: https://codeberg.org/atufi/reinkpy
  Kopia otrzymana od użytkownika jako reinkpy-main.zip (GitHub mirror firehills/reinkpy), commit zapisany w komentarzu archiwum: 48f172762556fcab5cb9feec08465904cf5d51c9. SHA256 ZIP: 420ab612cfe5fc4c9f53304e8a1d66955065b6c7cb300d2f2d8318eb4dda2f06. Oryginalny katalog reinkpy jest dołączony bez zmian; pozostałe oryginalne materiały w upstream/. Licencja AGPL-3.0-or-later; pełna treść LICENSE oraz upstream/LICENSE.
- Własny kod printer_core i tests jest w tej wersji udostępniony na AGPL-3.0-or-later. Nie należy traktować tego prototypu jako źródła z gotową zamkniętą licencją własnościową. Licencje copyleft dopuszczają użycie komercyjne, ale wymagają spełnienia warunków przy dystrybucji i/lub udostępnianiu zmodyfikowanego oprogramowania przez sieć. Nie ograniczają oprogramowania do użytku prywatnego.
- Dokumentacja techniczna epson_print_conf: https://ircama.github.io/epson_print_conf/ (EPSON-CTRL commands over SNMP, Examples for EEPROM access, Model-specific waste reset completion). Użyta do porównania publicznie opisanych ramek w testach i zidentyfikowania ograniczenia dotyczącego ukończenia resetu rodziny L3250. Nie dołączono kodu ani bazy tego projektu.
- Opcjonalny PyUSB (zależność instalowana osobno, nie jest dołączona do paczki). Program działa w symulatorze i trybie SNMP bez zależności zewnętrznych.
- Nie użyto żadnego kodu, zasobów, ani danych z zamkniętej aplikacji WIC.

W razie komercjalizacji sprawdzić warunki wszystkich licencji, w tym obowiązki dotyczące kodu źródłowego i bazy. Nie ma tu kluczy dostępu do WIC ani mechanizmów jego licencjonowania.

- Dekoder ST2 (v0.2.0) opracowano na podstawie publicznego opisu identyfikatorów pól ST2 w epson_print_conf i protokołu stanu ESC/P2 (https://gimp-print.sourceforge.io/reference-html/x952.html). Symulowany licznik i błąd są własną syntetyczną fiksturą testową, nie przepisem na przepełnienie rzeczywistej drukarki.

- Wersja 0.3.0 dodaje własną warstwę licencyjną. FastAPI i Uvicorn są zależnościami opcjonalnymi serwera, instalowanymi oddzielnie. Klient HTTP(S) używa standardowej biblioteki Python. Kod i baza upstream pozostają bez zmian.

- Wersja 0.4.0 zmienia własne rozliczenia kredytów i dodaje protokół potwierdzenia po restarcie oraz referencję zamówienia; bez zmian w kodzie i bazie upstream.
