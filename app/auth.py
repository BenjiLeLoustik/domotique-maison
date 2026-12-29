"""Connexion par e-mail et mot de passe. Chacun crée sa maison sur le site ; son propriétaire peut y inviter
d'autres personnes par un lien à usage unique."""
import hashlib
import ipaddress
import secrets
import time
from collections import deque

from .db import Db

LIFE = 90 * 86400  # prolongé à chaque utilisation : la tablette reste connectée
COOKIE = "__Host-maison"


def digest(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=2**26).hex()


def mark(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # la base ne contient pas de session réutilisable


def inside(ip: str, allowed: list[str]) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in ipaddress.ip_network(a) for a in allowed)


def suggestion(ip: str) -> str:
    """En IPv6, chaque appareil a sa propre adresse, qui change : on propose le réseau de la box (/64)."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    address = getattr(address, "ipv4_mapped", None) or address
    return str(address) if address.version == 4 else str(ipaddress.ip_network(f"{address}/64", strict=False))


def secret(password: str) -> dict:
    salt = secrets.token_hex(16)
    return {"salt": salt, "hash": digest(password, salt)}


def matches(user: dict | None, password: str) -> bool:
    # Même calcul quand l'e-mail est inconnu : la durée de réponse ne révèle rien.
    given = digest(password, user["salt"] if user else "00" * 16)
    return secrets.compare_digest(given, user["hash"] if user else "0" * 128) and user is not None


class Limiter:
    def __init__(self, window: int, per_ip: int, overall: int):
        self.window, self.per_ip, self.overall = window, per_ip, overall
        self.tries: deque[tuple[float, str]] = deque()

    def take(self, ip: str) -> bool:
        """Faux si la limite est atteinte. Compté avant toute vérification : des essais simultanés ne la contournent pas."""
        while self.tries and self.tries[0][0] < time.time() - self.window:
            self.tries.popleft()
        if len(self.tries) >= self.overall or sum(i == ip for _, i in self.tries) >= self.per_ip:
            return False
        self.tries.append((time.time(), ip))
        return True

    def forgive(self, ip: str) -> None:
        self.tries = deque(t for t in self.tries if t[1] != ip)


class Auth:
    def __init__(self, db: Db):
        self.db = db
        self.logins, self.signups = Limiter(900, 5, 50), Limiter(3600, 5, 30)
        self._from_single_home()
        homes = self.homes()  # rien ne doit survivre à une maison supprimée
        for (name,) in db.sql.execute("SELECT name FROM docs").fetchall():
            if ":" in name and name.partition(":")[2] not in homes:
                db.delete(name)

    def _from_single_home(self) -> None:
        """Avant, la base contenait un seul compte et une seule maison."""
        if not (user := self.db.read("user")):
            return
        uid, home = secrets.token_hex(8), secrets.token_hex(8)
        self.db.sql.execute("BEGIN IMMEDIATE")
        try:
            for name in ("config", "energie", "network"):
                self.db.sql.execute("UPDATE docs SET name = ? WHERE name = ?", (f"{name}:{home}", name))
            self.db.write("users", {uid: {**user, "home": home, "owner": True}})
            self.db.delete("user")
            self.db.sql.execute("UPDATE sessions SET user = ?", (uid,))
        except BaseException:
            self.db.sql.execute("ROLLBACK")
            raise
        self.db.sql.execute("COMMIT")

    # Utilisateurs
    def users(self) -> dict[str, dict]:
        return self.db.read("users") or {}

    def homes(self) -> set[str]:
        return {u["home"] for u in self.users().values()}

    def members(self, home: str) -> dict[str, dict]:
        return {i: u for i, u in self.users().items() if u["home"] == home}

    def find(self, email: str) -> tuple[str, dict] | tuple[None, None]:
        email = email.strip().lower()
        return next(((i, u) for i, u in self.users().items() if u["email"] == email), (None, None))

    def create(self, email: str, keys: dict, home: str | None = None) -> tuple[str, str]:
        """Sans `home`, crée une nouvelle maison dont cette personne est propriétaire."""
        users, uid = self.users(), secrets.token_hex(8)
        users[uid] = {"email": email.strip().lower(), **keys, "home": home or secrets.token_hex(8), "owner": home is None}
        self.db.write("users", users)
        return uid, users[uid]["home"]

    def set_password(self, uid: str, keys: dict) -> None:
        users = self.users()
        users[uid].update(keys)
        self.db.write("users", users)
        self.db.close_sessions(uid)

    def remove(self, uid: str) -> None:
        users = self.users()
        users.pop(uid, None)
        self.db.write("users", users)
        self.db.close_sessions(uid)

    def forget_home(self, home: str) -> None:
        for uid in self.members(home):
            self.remove(uid)
        self.db.write("links", {k: v for k, v in (self.db.read("links") or {}).items() if v["home"] != home})
        for name in ("config", "energie", "network"):
            self.db.delete(f"{name}:{home}")

    # Liens à usage unique : invitation, ou nouveau mot de passe (app/secours.py)
    def make_link(self, kind: str, home: str, life: int, uid: str = "") -> str:
        links = {k: v for k, v in (self.db.read("links") or {}).items() if v["expires"] > time.time()}
        token = secrets.token_urlsafe(32)
        links[mark(token)] = {"kind": kind, "home": home, "user": uid, "expires": time.time() + life}
        self.db.write("links", links)
        return token

    def link(self, kind: str, token: str) -> dict | None:
        found = (self.db.read("links") or {}).get(mark(token))
        return found if found and found["kind"] == kind and found["expires"] > time.time() else None

    def burn(self, token: str) -> None:
        links = self.db.read("links") or {}
        links.pop(mark(token), None)
        self.db.write("links", links)

    # Réseau autorisé, par maison
    def network(self, home: str) -> dict:
        return self.db.read(f"network:{home}") or {"on": False, "allowed": []}

    def set_network(self, home: str, on: bool, allowed: list[str]) -> None:
        self.db.write(f"network:{home}", {"on": on, "allowed": allowed})

    def admits(self, home: str, ip: str) -> bool:
        rule = self.network(home)
        return not rule["on"] or inside(ip, rule["allowed"])

    # Sessions
    def open(self, uid: str) -> str:
        token = secrets.token_urlsafe(32)
        self.db.open_session(mark(token), time.time() + LIFE, uid)
        return token

    def check(self, token: str) -> tuple[dict, bool] | None:
        """L'utilisateur connecté, et s'il faut prolonger son cookie."""
        if not token or not (row := self.db.session(mark(token))) or not (user := self.users().get(row[1])):
            return None
        renew = row[0] - time.time() < LIFE - 86400
        if renew:
            self.db.open_session(mark(token), time.time() + LIFE, row[1])
        return {**user, "id": row[1]}, renew

    def close(self, token: str) -> None:
        self.db.close_session(mark(token))
