"""Shelly Cloud Control avec le compte (OAuth « shelly-diy »).

L'utilisateur saisit son e-mail et son mot de passe sur la page de Shelly, qui renvoie un code
d'autorisation : l'application ne voit jamais le mot de passe. Les états arrivent en temps réel
par WebSocket et les commandes passent par la même liaison.
https://shelly-api-docs.shelly.cloud/cloud-control-api/real-time-events"""
import asyncio
import base64
import itertools
import json
import logging
import re
import time
from calendar import monthrange
from datetime import UTC, datetime

import aiohttp
import httpx

from .base import AuthError, ProviderError, Unconfirmed
from .shelly import ShellyBase, box_info, dig, number, parse

log = logging.getLogger("uvicorn.error")
CLIENT = "shelly-diy"


def claims(token: str) -> dict:
    """Contenu d'un jeton JWT : on y lit le serveur du compte et l'expiration."""
    try:
        part = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return data if isinstance(data, dict) else {}
    except (IndexError, ValueError):
        return {}


def server_of(token: str) -> str:
    host = re.sub(r"^https?://", "", str(claims(token).get("user_api_url", ""))).split("/")[0].split(":")[0].lower()
    if not re.fullmatch(r"[a-z0-9.-]+\.shelly\.cloud", host):
        raise ProviderError("L'autorisation renvoyée par Shelly est illisible. Recommencez la connexion.")
    return host


def stamp(status: dict) -> float | None:
    """Heure de la dernière mesure reçue par le cloud (UTC)."""
    try:
        return datetime.strptime(status["_updated"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


class ShellyAccount(ShellyBase):
    interval = 1.0
    ws_scheme, ws_port, http_scheme = "wss", 6113, "https"

    def __init__(self, config, transport=None):
        super().__init__(config, transport)
        self.base = f"{self.http_scheme}://{config['server']}"
        self.token = ""
        self.status: dict[str, dict] = {}
        self.meta: dict[str, dict] = {}
        self.settings: dict[str, dict] = {}
        self.raw_ids: dict[str, str] = {}
        self._trid = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._task: asyncio.Task | None = None
        self._synced = float("-inf")
        self._last = float("-inf")
        self._lock = asyncio.Lock()

    async def _access(self) -> str:
        if not self.token or claims(self.token).get("exp", 0) < time.time() + 60:
            try:
                r = await self.http.post(f"{self.base}/oauth/auth", data={
                    "client_id": CLIENT, "grant_type": "code", "code": self.config["code"]})
                body = r.json()
            except httpx.HTTPError:
                raise ProviderError("Le cloud Shelly ne répond pas.") from None
            except ValueError:
                raise ProviderError("Réponse inattendue du cloud Shelly.") from None
            token = dig(body, "access_token") or dig(body, "data", "access_token")
            if not isinstance(token, str) or not token:
                errors = dig(body, "errors")
                log.warning("Autorisation Shelly refusée (%s) : %s", r.status_code,
                            list(errors) if isinstance(errors, dict) else "sans détail")
                if r.status_code >= 500 or r.status_code == 429:
                    raise ProviderError("Le cloud Shelly est indisponible pour l'instant.")
                raise AuthError("L'autorisation Shelly n'est plus valable. Reconnectez-vous avec Shelly dans Paramètres.")
            self.token = token
        return self.token

    async def _api(self, path: str, method: str = "POST", **kwargs):
        async with self._lock:  # une requête par seconde
            await asyncio.sleep(max(0.0, self._last + 1.1 - time.monotonic()))
            token = await self._access()
            try:
                r = await self.http.request(method, self.base + path, headers={"Authorization": f"Bearer {token}"}, **kwargs)
                body = r.json()
            except httpx.HTTPError:
                raise ProviderError("Le cloud Shelly ne répond pas.") from None
            except ValueError:
                raise ProviderError("Réponse inattendue du cloud Shelly.") from None
            finally:
                self._last = time.monotonic()
        if r.status_code == 401:
            self.token = ""
            raise ProviderError("Session Shelly expirée, reconnexion en cours.")
        if r.status_code != 200:
            raise ProviderError(f"Shelly a répondu une erreur ({r.status_code}).")
        return body

    async def connect(self) -> None:
        await self._sync()
        await self._details()
        self._read()
        self._task = asyncio.create_task(self._listen())

    async def _sync(self) -> None:
        body = await self._api("/device/all_status", params={"show_info": "true", "no_shared": "true"})
        found = dig(body, "data", "devices_status")
        if not isinstance(found, dict):
            raise ProviderError("Shelly n'a pas renvoyé la liste des appareils.")
        self._synced = time.monotonic()
        for key, status in found.items():
            if not isinstance(status, dict):
                continue
            info = status.get("_dev_info") or {}
            if not re.fullmatch(r"G\d", info.get("gen") or "G1"):
                continue  # Bluetooth et appareils virtuels
            box = str(info.get("id") or key).lower()
            self.status[box] = status
            online = info.get("online", dig(status, "cloud", "connected") is not False)
            self.meta.setdefault(box, {}).update(online=bool(online), code=info.get("code") or "", at=stamp(status))

    async def _details(self) -> None:
        """Noms et réglages : facultatifs, tout reste utilisable sans."""
        try:
            devices = dig(await self._api("/interface/device/list"), "data", "devices")
            for d in devices.values() if isinstance(devices, dict) else []:
                if (box := self._known(dig(d, "id"))) and d.get("name"):
                    self.settings.setdefault(box, {})["name"] = d["name"]
        except ProviderError:
            pass
        ids = list(self.status)
        try:
            for i in range(0, len(ids), 10):
                body = await self._api("/v2/devices/api/get", json={"ids": ids[i:i + 10], "select": ["settings"]})
                for d in body if isinstance(body, list) else []:
                    if box := self._known(dig(d, "id")):
                        found = {k: v for k, v in (d.get("settings") or {}).items() if v is not None}
                        self.settings[box] = {**self.settings.get(box, {}), **found}
        except ProviderError:
            pass

    def _known(self, raw) -> str | None:
        """Shelly écrit le même identifiant en hexadécimal ou en décimal selon les endroits."""
        text = str(raw or "").lower()
        options = [text]
        if text.isdigit():
            options += [f"{int(text):012x}", f"{int(text):06x}"]
        return next((o for o in options if o in self.status), None)

    async def _listen(self) -> None:
        delay = 5
        while True:
            try:
                token = await self._access()
                url = f"{self.ws_scheme}://{self.config['server'].split(':')[0]}:{self.ws_port}/shelly/wss/hk_sock"
                async with aiohttp.ClientSession() as session, \
                        session.ws_connect(url, params={"t": token}, heartbeat=30) as ws:
                    self._ws, delay = ws, 5
                    self._synced = float("-inf")  # rattrape ce qui a changé pendant la coupure
                    async for message in ws:
                        if message.type == aiohttp.WSMsgType.TEXT:
                            self._event(message.data)
                self.token = ""
            except Exception as e:  # le type seulement : l'URL contient le jeton
                log.warning("Liaison Shelly interrompue (%s)", type(e).__name__)
            finally:
                self._ws = None
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    def _event(self, text: str) -> None:
        try:
            m = json.loads(text)
        except ValueError:
            return
        if dig(m, "event") == "Shelly:CommandResponse":
            waiting = self._waiting.pop(m.get("trid"), None)
            if waiting and not waiting.done():
                waiting.set_result(m.get("data"))
            return
        raw = dig(m, "device", "id")
        if not (box := self._known(raw)):
            return
        self.raw_ids[box] = str(raw)
        if m.get("event") == "Shelly:StatusOnChange" and isinstance(m.get("status"), dict):
            self.status[box] = {**self.status[box], **m["status"]}
            self.meta[box].update(online=True, at=time.time())
        elif m.get("event") == "Shelly:Online":
            self.meta[box]["online"] = m.get("online") == 1

    def _read(self) -> None:
        self._devices, self._boxes = [], []
        for box, status in self.status.items():
            meta, settings = self.meta[box], self.settings.get(box, {})
            self._devices += [{**d, "measured": meta.get("at")}
                              for d in parse(box, meta["code"], meta["online"], status, settings)]
            self._boxes.append(box_info(box, meta["code"], meta["online"], status, settings))

    async def poll(self) -> None:
        # Le temps réel suffit ; relecture complète de temps en temps, ou souvent s'il est coupé.
        if time.monotonic() - self._synced > (300 if self._ws else 10):
            await self._sync()
        self._read()

    async def period(self, native, unit, at):
        """L'historique de l'application Shelly."""
        box, comp, channel = native.rsplit("/", 2)
        if comp not in ("emeter", "em1"):
            return None
        if unit == "day":
            first = last = at
        elif unit == "month":
            first, last = f"{at}-01", f"{at}-{monthrange(int(at[:4]), int(at[5:]))[1]}"
        else:
            first, last = f"{at}-01-01", f"{at}-12-31"
        body = await self._api("/v2/statistics/power-consumption/em-1p", "GET", params={
            "id": box, "channel": channel, "date_range": "custom",
            "date_from": f"{first} 00:00:00", "date_to": f"{last} 23:59:59"})
        size, found = {"day": 13, "month": 10, "year": 7}[unit], {}
        for x in dig(body, "history") or []:
            if x.get("missing") or (wh := number(x.get("consumption"))) is None:
                continue
            label = str(x["datetime"]).replace(" ", "T")[:size]  # une ligne par tarif : on additionne
            found[label] = round(found.get(label, 0) + wh, 2)
        return found

    async def execute(self, commands) -> None:
        for native, action, value in commands:
            box, comp, channel = native.rsplit("/", 2)
            params: dict = {"id": int(channel)}
            if comp == "cover" and action == "position":
                cmd, params["pos"] = "roller_to_pos", value
            elif comp == "cover":
                cmd, params["go"] = "roller", {"open": "up", "close": "down"}.get(action, action)
            elif comp == "switch":
                cmd, params["turn"] = "relay", action
            else:
                cmd, params["turn"] = "light", "off" if action == "off" else "on"
                if action == "brightness":
                    params["gain" if self.status[box].get("mode") == "color" else "brightness"] = value
            await self._command(box, cmd, params)

    async def _command(self, box: str, cmd: str, params: dict) -> None:
        if not self.meta[box]["online"]:
            raise ProviderError("Ce Shelly est hors ligne.")
        if not self._ws:
            raise ProviderError("La liaison avec Shelly se rétablit. Réessayez dans quelques secondes.")
        trid = next(self._trid)
        self._waiting[trid] = answer = asyncio.get_running_loop().create_future()
        try:
            await self._ws.send_json({"event": "Shelly:CommandRequest", "trid": trid,
                                      "deviceId": self.raw_ids.get(box) or str(int(box, 16)),
                                      "data": {"cmd": cmd, "params": params}})
            data = await asyncio.wait_for(answer, 12)
        except (TimeoutError, aiohttp.ClientError, ConnectionError):
            raise Unconfirmed("Le Shelly n'a pas confirmé la commande.") from None
        finally:
            self._waiting.pop(trid, None)
        if isinstance(data, str) and re.fullmatch(r"[A-Z_]{4,}", data) or dig(data, "isok") is False:
            raise Unconfirmed("Le Shelly n'a pas confirmé la commande.")

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await super().close()
