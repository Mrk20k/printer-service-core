# PaperReset – instalator testowy Windows (v0.15.2)

Instalator jest testowy, bez podpisu Authenticode. Nie prosimy użytkowników o wyłączenie
Defendera, SmartScreen, Smart App Control ani o dodawanie wyjątków. Zaufany podpis
będzie osobnym etapem przed sprzedażą. Nawet podpis nie gwarantuje braku ostrzeżeń;
dla nowych plików SmartScreen ocenia też reputację. Nie używamy UPX, samorozpakowującej
się aplikacji onefile ani instalacji sterowników. NSIS instaluje pliki i skrót Menu Start
dla bieżącego użytkownika, w `%LOCALAPPDATA%\Programs\PaperReset`, bez uprawnień admina.

Docelowy klient mówi do `https://api.papersreset.pl` i używa normalnego TLS; wszelkie
niezakończone operacje i raporty pozostają w `%LOCALAPPDATA%\PaperReset\data\journals`,
także po odinstalowaniu. USB korzysta z istniejącego interfejsu EPSON Utility;
obsługa USB nie została rozszerzona na inne modele. W przypadku aktualizacji odinstaluj
najpierw starszą aplikację. Dane operacji pozostaną.

## 1. Budowa

### GitHub Actions

Po zmianie gałęzi `feature/printer-catalog` automatycznie powinno pojawić się
uruchomienie **Windows test installer**. W Actions wybierz ostatni pomyślny run.
Pobierz artefakt **PaperReset-Windows-x64-test** i wypakuj ZIP do katalogu.
Zawiera instalator i `release.json` z SHA-256, rozmiarem, wersją i commitem źródłowym.
Nie publikujemy pliku jako otwartego GitHub Release; docelowe pobieranie będzie na stronie.

Workflow uruchamia smoke test PySide6/libusb bez komunikacji z drukarką, sprawdza cichą
instalację i odinstalowanie, zachowanie danych i brak serwerowego `epson.toml` w paczce.
Sprawdzenie z rzeczywistą drukarką, Defenderem i kontem bez admina na Windows 11 pozostaje
konieczne. Jeśli GitHub Actions jest wyłączone lub artefakt się nie pojawi, zbuduj lokalnie.

### Lokalnie na Windows 11 x64

W PowerShell w repozytorium (potrzebny Git):

```powershell
winget install --id Python.Python.3.12 -e
winget install --id NSIS.NSIS -e
```

Otwórz ponownie PowerShell i wykonaj:

```powershell
cd D:\printer-service-core-lab
git switch feature/printer-catalog
git pull --ff-only
powershell -NoProfile -File packaging/windows/build.ps1
```

Jeżeli lokalna polityka uruchamiania skryptów nie dopuszcza tego pliku, **nie zmieniaj polityki**.
Zamiast tego wykonaj polecenia w PowerShell bezpośrednio:

```powershell
py -3.12 -m venv .venv-build
.\.venv-build\Scripts\python.exe -m pip install -r packaging/windows/requirements-build.txt
.\.venv-build\Scripts\python.exe packaging/windows/build.py
```

Wynik: `dist/windows/PaperReset-Setup-0.15.2-x64.exe` i `dist/windows/release.json`.
Bundler PyInstaller musi pracować na Windows. Build wymaga identyfikowalnej wersji Git
bez lokalnych zmian śledzonych plików. Powstaje też katalog `dist/windows/PaperReset`
z aplikacją i informacjami licencyjnymi. Wersje zależności zapisano w `licenses/dependencies.txt`;
nie są jeszcze w pełni przypięte haszami (przed produkcją przygotować lockfile
i pełny archiwum odpowiednich źródeł zależności).

Sprawdź SHA-256 i status podpisu:

```powershell
Get-FileHash .\dist\windows\PaperReset-Setup-0.15.2-x64.exe -Algorithm SHA256
Get-AuthenticodeSignature .\dist\windows\PaperReset-Setup-0.15.2-x64.exe
```

Na tym etapie oczekiwany jest `NotSigned`. Instalator testowy nie jest wydaniem
komercyjnym. Nie omijaj blokad Smart App Control. Gdy Windows zablokuje plik,
poczekaj na podpisaną wersję; aplikację można też testować dotychczasową metodą
uruchamiając źródła z VS Code.

## 2. Strona i Turnstile

W Cloudflare: **Turnstile → Add widget**, nazwa `PaperReset Download`,
hostname `papersreset.pl`, tryb **Managed**. Zachowaj site key i secret key.
Sekret pozostaje wyłącznie na Ubuntu. Nie przesyłaj go w czacie, zrzucie ekranu,
repozytorium ani poleceniu zapisującym historię.

Na Ubuntu:

```bash
cd ~/Printer-service/printer-service-core
git switch feature/printer-catalog
git pull --ff-only
sudo bash deploy/install-download.sh
```

Skrypt zapyta o oba klucze (sekret wklej na ślepo) i uruchomi niezależny serwis
na 127.0.0.1:9081 za nginx na 127.0.0.1:9080. Nie modyfikuje licencji, DB, panelu,
certyfikatów ani trasy API. W razie braku instalatora strona pokaże informację,
że plik nie jest dostępny. Wprowadzenie nowych kluczy: edytuj jako root
`/etc/paperreset-download/site.env` i `/etc/paperreset-download/turnstile-secret`,
następnie `sudo systemctl restart paperreset-download.service`. Nie wyświetlaj sekretu.

Lokalny test:

```bash
curl -i -H 'Host: papersreset.pl' http://127.0.0.1:9080/
```

W istniejącym Cloudflare Tunnel **papersreset-server → Routes → Add route →
Published application**:

- Subdomain: puste (domena główna)
- Domain: papersreset.pl
- Path: puste
- Service URL: `http://127.0.0.1:9080`

Jeśli Cloudflare nie pozwala dodać hosta przez konflikt istniejącego rekordu A
`papersreset.pl`, usuń **wyłącznie stary rekord A domeny głównej** wskazujący parking
domeny i dodaj trasę ponownie. Nie zmieniaj istniejącego `api.papersreset.pl`.
Tunel tworzy rekord DNS. Upewnij się, że strona wymusza HTTPS (Edge Certificates →
Always Use HTTPS lub reguła przekierowania dla hosta papersreset.pl), a Cache Rules
ustawia Bypass cache dla obu hostów. Nie przekierowuj portów routera.

Sprawdź: `https://papersreset.pl` oraz `https://api.papersreset.pl/health`.
Panel administratora nadal tylko `http://127.0.0.1:8765`.

## 3. Publikacja testowego instalatora

Skopiuj ZIP z Actions na Ubuntu (np. pendrive), rozpakuj do katalogu
`~/Downloads/PaperReset-Windows-x64-test` (użyj aktualnej ścieżki).
Sprawdź, czy znajdują się w nim dwa pliki obok siebie: EXE i release.json.
Na Ubuntu:

```bash
cd ~/Printer-service/printer-service-core
sudo bash deploy/publish-download.sh "$HOME/Downloads/PaperReset-Windows-x64-test"
```

Skrypt sprawdza rozmiar, nagłówek PE i SHA-256 i kopiuje wersję do katalogu
root-owned, atomowo aktywuje plik. Nie jest to skaner antywirusowy ani potwierdzenie podpisu.
Nie publikuj artefaktów niewiadomego pochodzenia. Strona wyświetla aktualną wersję,
rozmiar, SHA-256 i jawne ostrzeżenie o braku podpisu.

Pobieranie wyłącznie przez POST z ważnym tokenem Cloudflare Siteverify.
Serwer sprawdza success, dokładny hostname i action "download". Tokeny są jednorazowe.
Nie ma statycznego adresu instalatora. Turnstile ma ograniczyć automatyczne pobrania;
nie jest DRM. Kod źródłowy jest publiczny, a pobrany plik można skopiować.

## 4. Przed sprzedażą

- Kup podpis zaufanego wydawcy (np. Microsoft Artifact Signing, jeśli kwalifikujesz się,
  albo certyfikat code signing), podpisz aplikację, instalator i deinstalator
  z zaufanym znacznikiem czasu, sprawdź podpis. Dopiero wtedy rozszerz manifest i
  procedurę publikacji o produkcyjny podpis. Aktualnie publikator akceptuje tylko
  jawny kanał testowy; nie udaje, że plik jest podpisany.
- Przetestuj instalację, Wi-Fi/USB, aktualizację i deinstalację na czystym Windows 11;
  nie wyłączaj zabezpieczeń. W razie fałszywego alarmu zgłoś plik przez Microsoft Security Intelligence.
- Projekt wykorzystuje AGPL (komercyjna dystrybucja jest dopuszczalna z zachowaniem
  warunków licencji); repozytorium jest publiczne. W instalatorze są AGPL, informacje
  upstream, wersje zależności i link do dokładnego commita. Przed komercyjną wysyłką
  sprawdź pełne obowiązki dystrybucji kodu odpowiadającego binariom, Qt/PySide,
  libusb, Pythona i NSIS, i zapewnij odbiorcom wymagane źródła oraz informacje o licencji.
  Brak lokalnej bazy resetów w binarnym kliencie nie czyni kodu własnościowym.
- Nie wysyłaj kodu diagnostycznego bez informacji o telemetrii opisanej w DIAGNOSTICS.md.
