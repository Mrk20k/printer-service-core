# SPDX-License-Identifier: AGPL-3.0-or-later
$ErrorActionPreference = 'Stop'
Set-Location (Resolve-Path "$PSScriptRoot\..\..")
if (-not (Test-Path '.venv-build\Scripts\python.exe')) {
    py -3.12 -m venv .venv-build
    if ($LASTEXITCODE -ne 0) { throw 'Nie udało się utworzyć venv. Zainstaluj Python 3.12 x64.' }
}
$python = Resolve-Path '.venv-build\Scripts\python.exe'
& $python -m pip install -r packaging/windows/requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw 'Instalacja zależności nie powiodła się.' }
& $python packaging/windows/build.py
if ($LASTEXITCODE -ne 0) { throw 'Budowanie instalatora nie powiodło się.' }
