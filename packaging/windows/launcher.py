# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixed production endpoint; an installer user never needs Python or terminal flags."""
import json
import os
from pathlib import Path
import sys

SERVER = "https://api.papersreset.pl"


def journal_directory():
    return Path(os.environ["LOCALAPPDATA"]) / "PaperReset" / "data" / "journals"


def self_test(output):
    """Windows build smoke test: no device I/O, license request or EEPROM access."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    import libusb_package
    import psutil
    from printer_core import __version__
    from printer_core.usb_print import interfaces
    from printer_license.gui import Window
    from printer_license.desktop import DesktopController
    from printer_license.pending import PendingStore
    from importlib.resources import files
    # A missing libusb DLL or a mistakenly bundled profile DB fails the build.
    app = QApplication([])
    backend = libusb_package.get_libusb1_backend()
    if backend is None:
        raise RuntimeError("Bundled libusb backend not available")
    if files("reinkpy").joinpath("epson.toml").is_file():
        raise RuntimeError("Server-only profile data found in desktop bundle")
    path = journal_directory()
    window = Window(DesktopController(path), PendingStore(path), SERVER)
    assert window.reset.isEnabled() is False
    assert psutil.net_if_addrs() is not None
    # Native enumeration only, never open a printer during smoke.
    assert isinstance(interfaces(),tuple)
    window.close()
    Path(output).write_text(json.dumps({"version": __version__, "qt": True, "usb_backend": True,
                                       "profile_data_bundled": False, "usbprint_backend": True}), encoding="utf-8")
    app.quit()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        self_test(sys.argv[2])
        return 0
    if len(sys.argv) != 1:
        return 2
    from printer_license.gui import main as gui_main
    # Ignore ambient debug settings, custom CA and custom API URL.
    return gui_main(["--server", SERVER, "--ca-file", "", "--journal-dir",
                     str(journal_directory()), "--support", "printerpampersreset@gmail.com"])


if __name__ == "__main__":
    # PyInstaller's windowed mode uses None for stdout/stderr. Do not lose errors.
    try:
        raise SystemExit(main())
    except Exception as exc:
        if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
            Path(sys.argv[2]).write_text(json.dumps({"error":type(exc).__name__+": "+str(exc)}),
                                        encoding="utf-8")
            raise SystemExit(1)
        from ctypes import windll
        windll.user32.MessageBoxW(None, "Nie udało się uruchomić programu. Skontaktuj się z pomocą techniczną.",
                                  "PaperReset", 0x10)
        raise SystemExit(1)
