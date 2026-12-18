# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validate a locally staged release before making it available."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys

MAX_FILE = 200 * 1024 * 1024
REPO = "https://github.com/Mrk20k/printer-service-core"


@dataclass(frozen=True)
class Release:
    version: str
    file: str
    size: int
    sha256: str
    source_commit: str
    signed: bool
    channel: str
    path: Path

    @property
    def source_url(self):
        return f"{REPO}/tree/{self.source_commit}"


def load_release(directory, *, verify_hash=True):
    path = Path(directory).resolve(strict=True)
    metadata = path / "release.json"
    if metadata.stat().st_size > 8192:
        raise ValueError("Invalid manifest size")
    info = json.loads(metadata.read_text(encoding="utf-8"))
    fields = ("version","file","size","sha256","source_commit","signed","channel")
    if not isinstance(info,dict) or set(info)!=set(fields):
        raise ValueError("Invalid release manifest fields")
    v=info["version"]
    if not isinstance(v,str) or not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}",v):
        raise ValueError("Invalid release version")
    if info["file"]!=f"PaperReset-Setup-{v}-x64.exe":
        raise ValueError("Invalid installer name")
    if (type(info["size"]) is not int or not 1<=info["size"]<=MAX_FILE or
            not isinstance(info["sha256"],str) or not re.fullmatch(r"[a-f0-9]{64}",info["sha256"]) or
            not isinstance(info["source_commit"],str) or not re.fullmatch(r"[a-f0-9]{40}",info["source_commit"])):
        raise ValueError("Invalid release metadata")
    # Public testing is explicit and cannot accidentally advertise an unsigned
    # file as signed. A production signing workflow must be implemented later.
    if info["channel"]!="test" or info["signed"] is not False:
        raise ValueError("Only explicitly unsigned test releases are supported")
    artifact = path / info["file"]
    if artifact.is_symlink() or not artifact.is_file() or artifact.stat().st_size != info["size"]:
        raise ValueError("Missing or incorrectly sized installer")
    with artifact.open("rb") as f:
        # Basic PE structure and integrity, NOT a malware or signature check.
        if f.read(2)!=b"MZ":
            raise ValueError("Not a Windows executable")
        f.seek(60)
        offset=int.from_bytes(f.read(4),"little")
        if not 64<=offset<=min(info["size"]-4,1024*1024):
            raise ValueError("Invalid PE header")
        f.seek(offset)
        if f.read(4)!=b"PE\0\0":
            raise ValueError("Invalid PE signature")
        if verify_hash:
            f.seek(0)
            if hashlib.file_digest(f,"sha256").hexdigest()!=info["sha256"]:
                raise ValueError("Installer SHA-256 mismatch")
    return Release(**info,path=artifact)


if __name__=="__main__":
    release=load_release(sys.argv[1])
    print(f"{release.file}: SHA-256 {release.sha256}")
