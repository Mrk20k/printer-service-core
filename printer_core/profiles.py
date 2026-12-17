# SPDX-License-Identifier: AGPL-3.0-or-later
from collections import defaultdict
from importlib.resources import files
import re
import tomllib
from .models import PrinterIdentity, Profile, ServiceError

def normalize(name: str) -> str:
    name = re.sub(r"^EPSON\s+|\s+Series$", "", name.strip(), flags=re.I)
    return name.upper()

class TomlProfiles:
    """Replace with a database-backed implementation of ProfileRepository later."""
    def __init__(self, path=None):
        raw = (files("reinkpy").joinpath("epson.toml").read_bytes()
               if path is None else __import__("pathlib").Path(path).read_bytes())
        self.entries = defaultdict(list)
        for group in tomllib.loads(raw.decode("utf-8"))["EPSON"]:
            for name in group.get("models", ()):
                self.entries[normalize(name)].append(group)

    def get(self, identity: PrinterIdentity) -> Profile:
        if identity.manufacturer.strip().upper() != "EPSON":
            raise ServiceError("Obsługiwane są wyłącznie drukarki Epson.")
        name = normalize(identity.model)
        groups = self.entries.get(name, [])
        if len(groups) != 1:
            raise ServiceError("Brak jednoznacznego profilu modelu: " + name)
        g = groups[0]
        if "rkey" not in g or "wkey" not in g:
            raise ServiceError("Profil nie zawiera obu kluczy serwisowych.")
        values = {}
        # Same group selection as ReInkPy.reset_waste; no unrelated EEPROM writes.
        for item in g.get("mem", ()):
            if not re.search(r"waste counter", item.get("desc", ""), re.I):
                continue
            addrs = item["addr"]
            reset = item.get("reset", [0] * len(addrs))
            if len(addrs) != len(reset):
                raise ServiceError("Niespójna mapa resetu.")
            for addr, val in zip(addrs, reset):
                if addr in values and values[addr] != val:
                    raise ServiceError("Sprzeczne wartości adresu EEPROM.")
                values[addr] = val
        # The supplied ReInkPy snapshot has no completion logic.
        # Avoid asserting that L3250-family counter writes clear the overflow flag.
        needs_review = "L3250" in {normalize(x) for x in g["models"]}
        return Profile(name, tuple(g["models"]), int(g["rkey"]),
                       g["wkey"].encode("latin-1"), int(g.get("rlen", 2)),
                       int(g.get("wlen", 2)), tuple(values.items()),
                       completion_review=needs_review)

    def list_models(self):
        for name in sorted(self.entries):
            try:
                p = self.get(PrinterIdentity(name, ""))
                yield name, "review" if p.completion_review else "candidate"
            except ServiceError:
                yield name, "unavailable"
