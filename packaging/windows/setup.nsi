; SPDX-License-Identifier: AGPL-3.0-or-later
Unicode true
!include "MUI2.nsh"
!include "x64.nsh"
!include "LogicLib.nsh"
!ifndef APP_VERSION
  !error "APP_VERSION required"
!endif
!ifndef APP_DIR
  !error "APP_DIR required"
!endif
!ifndef OUT_FILE
  !error "OUT_FILE required"
!endif
Name "PaperReset"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\PaperReset"
RequestExecutionLevel user
; Do not compress executable libraries with executable packers.
SetCompressor /FINAL zlib
BrandingText "PaperReset"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=1033 "ProductName" "PaperReset"
VIAddVersionKey /LANG=1033 "CompanyName" "PaperReset"
VIAddVersionKey /LANG=1033 "FileDescription" "PaperReset Windows installer"
VIAddVersionKey /LANG=1033 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${APP_VERSION}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\app\PaperReset.exe"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${APP_DIR}\licenses\AGPL.txt"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Polish"

Function .onInit
  SetShellVarContext current
  SetRegView 64
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "Wymagany system Windows 64-bit."
    Abort
  ${EndIf}
  ; Fixed directory even with /D, and never write to HKLM.
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\PaperReset"
  ; Refuse overwrites to avoid mixing DLL versions. Uninstall preserves data.
  IfFileExists "$INSTDIR\app\PaperReset.exe" 0 done
    MessageBox MB_ICONINFORMATION "PaperReset jest już zainstalowany. Odinstaluj poprzednią wersję w Ustawieniach Windows. Dane diagnostyki i operacji pozostaną zachowane." /SD IDOK
    SetErrorLevel 1
    Abort
  done:
FunctionEnd

Section "PaperReset"
  SetOutPath "$INSTDIR\app"
  File /r "${APP_DIR}\*"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\PaperReset"
  CreateShortcut "$SMPROGRAMS\PaperReset\PaperReset.lnk" "$INSTDIR\app\PaperReset.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "DisplayName" "PaperReset"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "Publisher" "PaperReset"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "DisplayIcon" "$INSTDIR\app\PaperReset.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset" "NoRepair" 1
SectionEnd

Function un.onInit
  SetShellVarContext current
  SetRegView 64
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\PaperReset"
FunctionEnd

Section "Uninstall"
  ; No data or journals are deleted. Only the fixed application directory.
  ClearErrors
  RMDir /r "$INSTDIR\app"
  IfErrors 0 removed
    MessageBox MB_ICONSTOP "Zamknij program PaperReset, a następnie ponów odinstalowanie." /SD IDOK
    SetErrorLevel 1
    Abort
  removed:
  Delete "$SMPROGRAMS\PaperReset\PaperReset.lnk"
  RMDir "$SMPROGRAMS\PaperReset"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperReset"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
