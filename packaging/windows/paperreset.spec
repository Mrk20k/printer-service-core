# SPDX-License-Identifier: AGPL-3.0-or-later
# PyInstaller onedir; build.py creates PE version info separately.
import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

root = Path(SPECPATH).parent.parent
a = Analysis(
    [str(root / "packaging/windows/launcher.py")],
    pathex=[str(root)],
    binaries=collect_dynamic_libs("libusb_package"),
    datas=[],
    hiddenimports=collect_submodules("usb.backend") + ["libusb_package", "printer_core.usb_win", "printer_core.usb_print"],
    hookspath=[],
    excludes=["printer_license.service", "printer_license.api", "printer_license.admin",
              "printer_license.admin_views", "printer_license.admin_returns", "printer_license.backup",
              "printer_license.catalog", "printer_core.cli", "printer_core.lab", "reinkpy.ui",
              "fastapi", "uvicorn", "tkinter", "PyQt5", "PyQt6"],
    noarchive=False,
)
# Explicit removal even if a future package hook collects unrelated data.
def forbidden(path):
    name = str(path).lower().replace("\\", "/")
    return (name.endswith("epson.toml") or name.endswith((".sqlite3", ".key", ".pem", ".env"))
            or "/admin_static/" in name or "server.env" in name)

a.datas = [item for item in a.datas if not forbidden(item[0])]
a.binaries = [item for item in a.binaries if not forbidden(item[0])]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="PaperReset",
          debug=False, strip=False, upx=False, console=False,
          version=os.environ["PAPERRESET_VERSION_RESOURCE"])
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="PaperReset")
