"""Photos d'un dossier Google Drive, pour la veille. Accès en lecture seule.

Rien n'est copié ici : le serveur transmet les images à l'écran sans les enregistrer, et le jeton Google ne le
quitte jamais. Google Photos ne laisse plus les applications lire les albums (mars 2025), d'où Google Drive."""
import asyncio
import base64
import hashlib
import re
import secrets
import time
from urllib.parse import urlencode, urlsplit

import httpx

from .db import Db
from .providers import ProviderError
from .store import Store

SIGN_IN = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/drive/v3"
IMAGES = ".googleusercontent.com"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "application/vnd.google-apps.folder"
SHOWN = ("image/jpeg", "image/png", "image/webp", "image/gif")  # ce qu'un navigateur sait afficher
MAX_PHOTOS, MAX_FOLDERS, BIGGEST = 5000, 300, 25 * 1024 * 1024
FRESH = 1800  # durée de vie de la liste ; les liens de Google durent quelques heures
RETURN = "/api/google/retour"


def client(db: Db) -> dict | None:
    """Clé Google du serveur, commune à toutes les maisons. Voir google_cle.py."""
    return db.read("google")


class SignIn:
    """Connexions Google en cours : chacune ne vaut que pour la personne qui l'a commencée, dix minutes."""

    def __init__(self):
        self.waiting: dict[str, dict] = {}

    def begin(self, key: dict, user: str, back: str) -> str:
        now = time.time()
        self.waiting = {s: w for s, w in self.waiting.items() if w["until"] > now and w["user"] != user}
        state, proof = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        self.waiting[state] = {"user": user, "proof": proof, "back": back, "until": now + 600}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).rstrip(b"=").decode()
        return f"{SIGN_IN}?" + urlencode({
            "client_id": key["id"], "redirect_uri": back, "response_type": "code", "scope": SCOPE, "state": state,
            "access_type": "offline", "prompt": "consent", "code_challenge": challenge, "code_challenge_method": "S256"})

    def finish(self, state: str, user: str) -> dict:
        found = self.waiting.get(state)
        if not found or found["user"] != user or found["until"] < time.time():
            raise ProviderError("Cette connexion Google a expiré. Recommencez.")
        return self.waiting.pop(state)


class Photos:
    def __init__(self, store: Store, transport=None):
        self.store = store
        self.http = httpx.AsyncClient(timeout=20, transport=transport)
        self.busy = asyncio.Semaphore(3)
        self.lock = asyncio.Lock()
        self.problem = ""  # dernier échec de connexion, à montrer au retour de Google
        self._forget()

    def _forget(self) -> None:
        self.token, self.until = "", 0.0
        self.found: dict[str, dict] = {}
        self.read_at = 0.0

    @property
    def account(self) -> dict | None:
        return self.store.data.get("google")

    def report(self) -> dict:
        a = self.account
        return {"email": a["email"], "folder": a.get("folder"), "broken": a.get("broken", False)} if a else {}

    async def _post(self, data: dict) -> dict:
        try:
            r = await self.http.post(TOKEN, data=data)
            body = r.json()
        except (httpx.HTTPError, ValueError):
            raise ProviderError("Google ne répond pas.") from None
        if r.status_code != 200:
            if isinstance(body, dict) and body.get("error") == "invalid_grant" and self.account and data["grant_type"] == "refresh_token":
                self.account["broken"] = True
                self.store.save()
                raise ProviderError("Google demande de vous reconnecter (Paramètres, Connexions).")
            raise ProviderError("Google a refusé la connexion. Vérifiez la clé Google du serveur.")
        return body

    async def connect(self, key: dict, code: str, proof: str, back: str) -> None:
        got = await self._post({"grant_type": "authorization_code", "code": code, "code_verifier": proof,
                                "redirect_uri": back, "client_id": key["id"], "client_secret": key["secret"]})
        if SCOPE not in got.get("scope", "").split() or not got.get("refresh_token"):
            raise ProviderError("Google n'a pas donné accès aux photos : cochez la case Google Drive sur sa page.")
        old = self.account
        self._forget()
        self.token, self.until = got["access_token"], time.time() + got.get("expires_in", 3600) - 60
        who = (await self._api("/about", {"fields": "user(emailAddress)"}, key)).get("user", {}).get("emailAddress", "")
        folder = old.get("folder") if old and old["email"] == who else None
        self.store.data["google"] = {"email": who, "refresh": got["refresh_token"], "folder": folder}
        self.store.save()

    async def disconnect(self) -> None:
        if a := self.store.data.pop("google", None):
            self.store.save()
            self._forget()
            try:
                await self.http.post(REVOKE, data={"token": a["refresh"]})
            except httpx.HTTPError:
                pass  # oublié ici de toute façon

    async def _access(self, key: dict | None) -> str:
        async with self.lock:
            if time.time() >= self.until:
                if not self.account:
                    raise ProviderError("Aucun compte Google connecté.")
                if self.account.get("broken"):
                    raise ProviderError("Google demande de vous reconnecter (Paramètres, Connexions).")
                if not key:
                    raise ProviderError("La clé Google n'est pas installée sur le serveur.")
                got = await self._post({"grant_type": "refresh_token", "refresh_token": self.account["refresh"],
                                        "client_id": key["id"], "client_secret": key["secret"]})
                self.token, self.until = got["access_token"], time.time() + got.get("expires_in", 3600) - 60
            return self.token

    async def _api(self, path: str, params: dict, key: dict | None) -> dict:
        try:
            r = await self.http.get(API + path, params=params, headers={"Authorization": f"Bearer {await self._access(key)}"})
            if r.status_code == 401:
                self.until = 0
            if r.status_code == 403:
                raise ProviderError("Google Drive refuse l'accès. Vérifiez que l'API Google Drive est activée dans votre projet Google.")
            if r.status_code == 404:
                raise ProviderError("Ce dossier n'existe plus dans Google Drive.")
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            raise ProviderError("Google Drive ne répond pas.") from None

    async def _files(self, query: str, fields: str, key: dict | None, most: int, order: str = "") -> list[dict]:
        out, page = [], ""
        while len(out) < most:
            got = await self._api("/files", {
                "q": f"({query}) and trashed = false", "fields": f"nextPageToken,files({fields})", "pageSize": min(1000, most - len(out)),
                "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", **({"orderBy": order} if order else {}),
                **({"pageToken": page} if page else {})}, key)
            out += got.get("files", [])
            if not (page := got.get("nextPageToken")):
                break
        return out

    async def folders(self, parent: str, key: dict | None) -> dict:
        """Sous-dossiers de `parent` (« root » : Mon Drive, « shared » : partagés avec moi) et nombre de photos directes."""
        inside = "sharedWithMe = true" if parent == "shared" else f"'{parent}' in parents"
        found = await self._files(f"{inside} and mimeType = '{FOLDER}'", "id,name", key, 500, "name_natural")
        count = 0 if parent == "shared" else len(await self._files(f"{inside} and mimeType contains 'image/'", "id", key, 1000))
        return {"folders": [{"id": f["id"], "name": f["name"]} for f in found], "photos": count}

    async def choose(self, folder: str, key: dict | None) -> None:
        got = await self._api(f"/files/{folder}", {"fields": "id,name,mimeType", "supportsAllDrives": "true"}, key)
        if got.get("mimeType") != FOLDER or not self.account:
            raise ProviderError("Ce n'est pas un dossier.")
        self.account["folder"] = {"id": folder, "name": got["name"]}  # « root » reste « root »
        self.store.save()
        self.found, self.read_at = {}, 0.0

    async def _read(self, key: dict | None) -> None:
        folder = (self.account or {}).get("folder")
        if not folder:
            raise ProviderError("Choisissez d'abord un dossier de photos (Paramètres, Connexions).")
        found, todo, seen = {}, [folder["id"]], {folder["id"]}
        while todo and len(found) < MAX_PHOTOS:
            some, todo = todo[:20], todo[20:]
            where = " or ".join(f"'{f}' in parents" for f in some)
            for f in await self._files(f"({where}) and (mimeType contains 'image/' or mimeType = '{FOLDER}')",
                                       "id,mimeType,size,thumbnailLink", key, MAX_PHOTOS):
                if f["mimeType"] == FOLDER:
                    if f["id"] not in seen and len(seen) < MAX_FOLDERS:
                        seen.add(f["id"])
                        todo.append(f["id"])
                elif len(found) < MAX_PHOTOS:
                    found[f["id"]] = f
        if (self.account or {}).get("folder") == folder:
            self.found, self.read_at = found, time.time()

    async def list(self, key: dict | None) -> list[str]:
        if time.time() - self.read_at > FRESH:
            async with self.busy:
                await self._read(key)
        return list(self.found)

    async def image(self, photo: str, size: int, key: dict | None) -> tuple[bytes, str]:
        """Seules les photos du dossier choisi sont servies, réduites à la taille de l'écran."""
        if time.time() - self.read_at > FRESH:
            await self.list(key)
        if photo not in self.found:
            raise ProviderError("Photo introuvable.")
        f = self.found[photo]
        async with self.busy:
            link = f.get("thumbnailLink") or ""
            where = urlsplit(link)
            if where.scheme == "https" and (where.hostname or "").endswith(IMAGES):
                got = await self._download(re.sub(r"=[swh]\d+[^=/]*$", "", link) + f"=s{size}", {}, key)
                if got:
                    return got
            if f["mimeType"] in SHOWN and int(f.get("size") or BIGGEST + 1) <= BIGGEST:
                if got := await self._download(f"{API}/files/{photo}", {"alt": "media", "supportsAllDrives": "true"}, key):
                    return got
        raise ProviderError("Google n'a pas pu fournir cette photo.")

    async def _download(self, url: str, params: dict, key: dict | None) -> tuple[bytes, str] | None:
        headers = {"Authorization": f"Bearer {await self._access(key)}"}
        try:
            async with self.http.stream("GET", url, params=params or None, headers=headers) as r:
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if r.status_code != 200 or kind not in SHOWN:
                    return None
                body = bytearray()
                async for part in r.aiter_bytes():
                    body += part
                    if len(body) > BIGGEST:
                        return None
                return bytes(body), kind
        except httpx.HTTPError:
            return None
