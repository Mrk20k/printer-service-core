# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build a test installer in a fresh Windows venv. No signing keys are used."""
from hashlib import sha256
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build" / "windows"
DIST = ROOT / "dist" / "windows"
PACKAGING = ROOT / "packaging" / "windows"


def run(*args, **kwargs):
    subprocess.run([str(x) for x in args], cwd=ROOT, check=True, **kwargs)


def sha(path):
    with path.open("rb") as f:
        return __import__("hashlib").file_digest(f, "sha256").hexdigest()


def version():
    return __import__("tomllib").loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def source_commit():
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise SystemExit("Cannot identify exact source revision")
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT).strip():
        raise SystemExit("Commit changes before producing an identifiable installer.")
    return commit


def version_info(v):
    version_tuple = tuple(map(int, v.split("."))) + (0,)
    return f"""VSVersionInfo(
 ffi=FixedFileInfo(filevers={version_tuple!r}, prodvers={version_tuple!r},
 mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0,0)),
 kids=[StringFileInfo([StringTable('040904b0', [
 StringStruct('CompanyName','PaperReset'), StringStruct('FileDescription','PaperReset'),
 StringStruct('FileVersion','{v}'), StringStruct('InternalName','PaperReset'),
 StringStruct('OriginalFilename','PaperReset.exe'), StringStruct('ProductName','PaperReset'),
 StringStruct('ProductVersion','{v}')])]), VarFileInfo([VarStruct('Translation',[1033,1200])])])"""


def notices(app, commit):
    target = app / "licenses"
    target.mkdir()
    shutil.copyfile(ROOT / "LICENSE", target / "AGPL.txt")
    shutil.copyfile(ROOT / "UPSTREAM.md", target / "UPSTREAM.md")
    # Keep upstream wheel notices and metadata, not arbitrary package contents.
    packages = []
    for dist in sorted(distributions(), key=lambda d: d.metadata.get("Name", "").lower()):
        name = dist.metadata.get("Name", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+",name):
            continue
        packages.append(f"{name}=={dist.version}")
        directory = target / name
        n=0
        for f in dist.files or []:
            base = f.name.lower()
            if (".dist-info" in str(f) and (base.startswith(("license","copying","notice"))
                                             or "/licenses/" in str(f).replace("\\","/").lower()
                                             or base=="metadata")):
                path = Path(dist.locate_file(f))
                if path.is_file():
                    directory.mkdir(exist_ok=True)
                    n+=1
                    shutil.copyfile(path, directory / f"{n}-{f.name}")
    (target / "dependencies.txt").write_text("\n".join(packages)+"\n",encoding="utf-8")
    (target / "SOURCE.txt").write_text(
        f"PaperReset is AGPL-3.0-or-later. Corresponding project source and build scripts:\n"
        f"https://github.com/Mrk20k/printer-service-core/tree/{commit}\n"
        "Bundled third-party packages are separately licensed; see package notices and exact versions here.\n"
        "Qt for Python sources: https://code.qt.io/cgit/pyside/pyside-setup.git/\n"
        "Qt sources: https://download.qt.io/official_releases/qt/\n"
        "libusb sources: https://github.com/libusb/libusb\n"
        "PyInstaller sources: https://github.com/pyinstaller/pyinstaller\n"
        "NSIS sources: https://github.com/kichik/nsis\n"
        "Python sources: https://www.python.org/downloads/source/\n"
        "Other Python dependency sources: https://pypi.org/ (see dependencies.txt).\n"
        "The Qt and USB DLLs are separate replaceable files. No device driver is installed.\n",
        encoding="utf-8")


def smoke(exe):
    result = BUILD / "smoke.json"
    result.unlink(missing_ok=True)
    env = os.environ.copy()
    # Smoke must not write an actual customer's data.
    env["LOCALAPPDATA"] = str(BUILD / "smoke-profile")
    subprocess.run([str(exe), "--self-test", str(result)], check=True,
                   timeout=45, env=env, cwd=BUILD)
    data = json.loads(result.read_text(encoding="utf-8"))
    if data != {"version":version(),"qt":True,"usb_backend":True,"profile_data_bundled":False,"usbprint_backend":True}:
        raise RuntimeError(f"Smoke failed: {data}")
    return data


def main():
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64","x86_64") or sys.maxsize<2**32:
        raise SystemExit("Build on 64-bit Windows with 64-bit Python.")
    v=version()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",v):
        raise SystemExit("Invalid version")
    commit=source_commit()
    BUILD.mkdir(parents=True,exist_ok=True)
    DIST.mkdir(parents=True,exist_ok=True)
    resource=BUILD/"version.txt"
    resource.write_text(version_info(v),encoding="utf-8")
    env=os.environ.copy()
    env["PAPERRESET_VERSION_RESOURCE"]=str(resource)
    run(sys.executable,"-m","PyInstaller","--noconfirm","--clean","--distpath",DIST,
        "--workpath",BUILD/"pyinstaller",PACKAGING/"paperreset.spec",env=env)
    app=DIST/"PaperReset"
    for p in app.rglob("*"):
        if p.is_file() and (p.name.lower() in ("epson.toml","server.env") or p.suffix.lower() in (".sqlite3",".key")):
            raise RuntimeError(f"Unexpected server file {p.name}")
    notices(app,commit)
    smoke(app/"PaperReset.exe")
    makensis = shutil.which("makensis") or str(Path(os.environ.get("ProgramFiles(x86)",r"C:\Program Files (x86)"))/"NSIS"/"makensis.exe")
    if not Path(makensis).exists():
        raise SystemExit("Install NSIS 3 first (makensis.exe).")
    name=f"PaperReset-Setup-{v}-x64.exe"
    setup=DIST/name
    setup.unlink(missing_ok=True)
    run(makensis,f"/DAPP_VERSION={v}",f"/DAPP_DIR={app}",f"/DOUT_FILE={setup}",PACKAGING/"setup.nsi")
    manifest={"version":v,"file":name,"size":setup.stat().st_size,"sha256":sha(setup),
              "source_commit":commit,"signed":False,"channel":"test"}
    (DIST/"release.json").write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(manifest,indent=2))
    print("Test build only: unsigned installer may be blocked by Windows.")

if __name__=="__main__":
    main()
