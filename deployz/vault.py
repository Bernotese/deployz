"""Encryption for secrets. The key is stored in the data directory (0600)."""
import os
from pathlib import Path

from cryptography.fernet import Fernet


class Vault:
    def __init__(self, data_dir: Path):
        key_file = data_dir / "secret.key"
        if not key_file.exists():
            fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(Fernet.generate_key())
        self._fernet = Fernet(key_file.read_bytes())

    def seal(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode())

    def open(self, blob: bytes) -> str:
        return self._fernet.decrypt(blob).decode()
