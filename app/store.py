"""Comptes et personnalisations, chiffrés dans la base."""
from .db import Db


class Store:
    def __init__(self, db: Db, home: str):
        self.db, self.name = db, f"config:{home}"
        self.data = {"accounts": [], "overrides": {}, "programs": [], "place": None}
        self.data.update(self.db.read(self.name) or {})

    @property
    def accounts(self) -> list[dict]:
        return self.data["accounts"]

    @property
    def overrides(self) -> dict[str, dict]:
        return self.data["overrides"]

    @property
    def programs(self) -> list[dict]:
        return self.data["programs"]

    def save(self) -> None:
        self.db.write(self.name, self.data)
