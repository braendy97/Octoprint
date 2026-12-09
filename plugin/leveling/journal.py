"""Persist mesh recovery information before any mesh modification."""

import json
import os
from pathlib import Path
import tempfile


class MeshJournal:
    def __init__(self, path):
        self.path = Path(path)

    def exists(self):
        return self.path.exists()

    def read(self):
        with self.path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def write(self, data):
        self.path.parent.mkdir(
            parents=True, exist_ok=True
        )

        temporary = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=".leveling-",
                suffix=".tmp",
                delete=False
            ) as handle:
                temporary = Path(handle.name)

                json.dump(
                    data, handle,
                    ensure_ascii=True,
                    allow_nan=False,
                    sort_keys=True,
                    indent=2
                )

                handle.flush()
                os.fsync(handle.fileno())

            os.replace(temporary, self.path)

            # Flush directory metadata where supported.
            if hasattr(os, "O_DIRECTORY"):
                fd = os.open(
                    self.path.parent,
                    os.O_RDONLY | os.O_DIRECTORY
                )

                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def clear(self):
        self.path.unlink(missing_ok=True)
