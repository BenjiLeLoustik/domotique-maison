"""Connexion par e-mail et mot de passe, un seul compte. Le premier visiteur le crée sur le site ;
ensuite la création est fermée. app/compte.py dépanne en cas d'oubli."""
import hashlib
import ipaddress
import secrets
import time
from collections import deque

from .db import Db

LIFE = 90 * 86400  # prolongé à chaque utilisation : la tablette reste connectée
WINDOW, PER_IP, OVERALL = 900, 5, 50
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


class Auth:
    def __init__(self, db: Db):
        self.db = db
        self.failures: deque[tuple[float, str]] = deque()

    @property
    def email(self) -> str | None:
        user = self.db.read("user")
        return user and user["email"]

    def set_user(self, email: str, password: str) -> None:
        salt = secrets.token_hex(16)
        self.db.write("user", {"email": email.strip().lower(), "salt": salt, "hash": digest(password, salt)})
        self.db.close_sessions()

    @property
    def network(self) -> dict:
        return self.db.read("network") or {"on": False, "allowed": []}

    def admits(self, ip: str) -> bool:
        rule = self.network
        return not rule["on"] or inside(ip, rule["allowed"])

    def blocked(self, ip: str) -> bool:
        while self.failures and self.failures[0][0] < time.time() - WINDOW:
            self.failures.popleft()
        return len(self.failures) >= OVERALL or sum(i == ip for _, i in self.failures) >= PER_IP

    def attempt(self, ip: str) -> None:
        """Compté avant la vérification : des essais simultanés ne contournent pas la limite."""
        self.failures.append((time.time(), ip))

    def forgive(self, ip: str) -> None:
        self.failures = deque(f for f in self.failures if f[1] != ip)

    @staticmethod
    def matches(user: dict | None, email: str, password: str) -> bool:
        # Même calcul quand l'e-mail est faux : la durée de réponse ne révèle rien.
        given = digest(password, user["salt"] if user else "00" * 16)
        good_mail = bool(user) and secrets.compare_digest(email.strip().lower().encode(), user["email"].encode())
        return secrets.compare_digest(given, user["hash"] if user else "0" * 128) and good_mail

    def open(self) -> str:
        token = secrets.token_urlsafe(32)
        self.db.open_session(mark(token), time.time() + LIFE)
        return token

    def check(self, token: str) -> str | None:
        """None : pas connecté. « renew » : connecté, cookie à prolonger. « ok » sinon."""
        if not token or not (expires := self.db.session(mark(token))):
            return None
        if expires - time.time() < LIFE - 86400:
            self.db.open_session(mark(token), time.time() + LIFE)
            return "renew"
        return "ok"

    def close(self, token: str = "") -> None:
        self.db.close_sessions(mark(token) if token else None)
