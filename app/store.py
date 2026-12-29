"""Comptes et personnalisations, chiffrés dans la base."""
from .db import Db


class Store:
    def __init__(self, folder: str):
        self.db = Db(folder)
        self.db.take_over("config", "config.json")
        self.data = {"accounts": [], "overrides": {}, "programs": [], "place": None}
        self.data.update(self.db.read("config") or {})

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
        self.db.write("config", self.data)
