# SPDX-License-Identifier: AGPL-3.0-or-later
"""JSONL write-ahead journal; every event is flushed before continuing."""
import json
import os
from pathlib import Path
import re

class JsonlJournal:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _path(self, operation_id):
        if not re.fullmatch(r"[a-f0-9]{32}", operation_id):
            raise ValueError("Invalid operation id")
        return self.directory / (operation_id + ".jsonl")

    def create(self, operation_id, record):
        path = self._path(operation_id)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            self._write(f, record)
        if os.name == "posix":
            fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def append(self, operation_id, event):
        with self._path(operation_id).open("a", encoding="utf-8") as f:
            self._write(f, event)

    @staticmethod
    def _write(f, event):
        f.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        f.flush()
        os.fsync(f.fileno())
