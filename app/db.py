"""Base SQLite dont tout le contenu est chiffré. La clé vit dans un autre dossier que la base :
une copie de la base seule est illisible."""
import json
import os
import sqlite3
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


def private(path: Path, content: bytes = b"") -> None:
    """Crée un fichier lisible par son seul propriétaire ; échoue s'il existe déjà."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(content)


class Db:
    def __init__(self, folder: str):
        self.folder = Path(folder)
        path = self.folder / "maison.db"
        if not path.exists():
            private(path)
        self.sql = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
        self.sql.execute("CREATE TABLE IF NOT EXISTS docs (name TEXT PRIMARY KEY, value BLOB NOT NULL)")
        self.sql.execute("CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, expires REAL NOT NULL)")
        key = Path(os.environ.get("KEY_FILE") or self.folder / "maison.cle")
        if not key.exists():
            if self.sql.execute("SELECT 1 FROM docs").fetchone():
                raise RuntimeError(f"Clé de chiffrement introuvable ({key}) : remettez-la en place pour lire la base.")
            private(key, Fernet.generate_key())
        self.box = Fernet(key.read_bytes().strip())

    def read(self, name: str):
        row = self.sql.execute("SELECT value FROM docs WHERE name = ?", (name,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(self.box.decrypt(row[0]))
        except InvalidToken:
            raise RuntimeError("La clé de chiffrement ne correspond pas à la base.") from None

    def write(self, name: str, value) -> None:
        blob = self.box.encrypt(json.dumps(value, ensure_ascii=False).encode())
        self.sql.execute("INSERT OR REPLACE INTO docs VALUES (?, ?)", (name, blob))

    def take_over(self, name: str, old: str) -> None:
        """Reprend un ancien fichier JSON, puis le retire une fois la copie chiffrée relue."""
        path = self.folder / old
        if not path.exists() or self.read(name) is not None:
            return
        value = json.loads(path.read_text())
        self.write(name, value)
        if self.read(name) == value:
            path.unlink()

    def open_session(self, token: str, expires: float) -> None:
        self.sql.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        self.sql.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?)", (token, expires))

    def session(self, token: str) -> float | None:
        row = self.sql.execute("SELECT expires FROM sessions WHERE token = ? AND expires > ?", (token, time.time())).fetchone()
        return row and row[0]

    def close_sessions(self, token: str | None = None) -> None:
        if token:
            self.sql.execute("DELETE FROM sessions WHERE token = ?", (token,))
        else:
            self.sql.execute("DELETE FROM sessions")
