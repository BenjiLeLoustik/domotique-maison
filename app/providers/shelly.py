"""Shelly, par le cloud (clé d'autorisation) ou en direct sur le réseau local (Gen1 et Gen2+)."""
import asyncio
import csv
import re
import time
from datetime import UTC, datetime

import httpx

from ..energy import hour_key
from .base import AuthError, Provider, ProviderError, Unconfirmed


def number(v):
    return round(v, 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def clean(state: dict) -> dict:
    return {k: v for k, v in state.items() if v is not None}


def dig(d, *keys):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


MODELS = {
    "SHEM": "Shelly EM", "SHEM-3": "Shelly 3EM", "SHSW-1": "Shelly 1", "SHSW-L": "Shelly 1L",
    "SHSW-PM": "Shelly 1PM", "SHSW-21": "Shelly 2", "SHSW-25": "Shelly 2.5", "SHSW-44": "Shelly 4Pro",
    "SHPLG-1": "Shelly Plug", "SHPLG-S": "Shelly Plug S", "SHDM-1": "Shelly Dimmer", "SHDM-2": "Shelly Dimmer 2",
    "SHRGBW2": "Shelly RGBW2", "SHBLB-1": "Shelly Bulb", "SHBDUO-1": "Shelly Duo", "SHHT-1": "Shelly H&T",
}
PARTS = {"switch": "sortie", "cover": "volet", "emeter": "pince", "em": "mesure", "em1": "mesure", "pm1": "mesure"}


def model_name(code: str) -> str:
    return MODELS.get(code) or (code if not code or code.lower().startswith("shelly") else f"Shelly {code}")


def box_name(box_id: str, model: str, settings: dict) -> str:
    return dig(settings, "sys", "device", "name") or settings.get("name") \
        or model_name(model) or f"Shelly {box_id[-6:]}"


def parse(box_id: str, model: str, online: bool, status: dict, settings: dict) -> list[dict]:
    """Un boîtier physique donne un appareil par sortie et par mesure."""
    name = box_name(box_id, model, settings)
    found = _gen2(status, settings) if any(":" in k for k in status) else _gen1(status, settings)
    count = {comp: sum(1 for f in found if f[0] == comp) for comp in {f[0] for f in found}}
    devices = []
    for comp, channel, kind, own_name, caps, state in found:
        part = PARTS.get(comp, "")
        if own_name:
            label = own_name
        elif len(found) == 1:
            label = name
        elif comp == "emeter":
            label = f"Pince {channel + 1}"
        elif comp == "switch" and count[comp] == 1:
            label = f"Relais {name}"
        else:
            label = f"{name} {part} {channel + 1}".replace("  ", " ")
        devices.append({
            "id": f"{box_id}/{comp}/{channel}", "name": label, "room": "", "kind": kind,
            "model": model_name(model), "group": box_id, "available": online,
            "caps": caps, "state": clean(state),
        })
    return devices


def version(text) -> str | None:
    m = re.search(r"\d+\.\d+\.\d+(-(?:beta|rc)\d*)?", str(text or ""))
    return m.group(0) if m else None


def box_info(box_id: str, model: str, online: bool, status: dict, settings: dict, firmware=None) -> dict:
    """État de santé du boîtier lui-même."""
    wifi = status.get("wifi") or status.get("wifi_sta") or {}
    update = version(dig(status, "sys", "available_updates", "stable", "version"))
    if dig(status, "update", "has_update"):
        update = version(dig(status, "update", "new_version"))
    chip = status.get("temperature") if not isinstance(status.get("temperature"), dict) else None
    if chip is None:
        chip = next((t for k, v in status.items() if ":" in k and not k.startswith("temperature")
                     and (t := dig(v, "temperature", "tC")) is not None), None)
    return {"id": box_id, "name": box_name(box_id, model, settings), "model": model_name(model),
            "online": online, **clean({
                "wifi": number(wifi.get("rssi")), "cloud": dig(status, "cloud", "connected"),
                "uptime": dig(status, "sys", "uptime") or status.get("uptime"),
                "firmware": version(firmware or settings.get("fw") or dig(status, "update", "old_version")
                                    or dig(settings, "sys", "device", "fw_id")),
                "update": update, "chip": number(chip), "overheat": status.get("overtemperature"),
            })}


DAYS = ["lun", "mar", "mer", "jeu", "ven", "sam", "dim"]


def rule_text(rule: str) -> str:
    """« 2330-0123456-on » -> « 23h30 : marche, tous les jours »."""
    m = re.fullmatch(r"(\d\d)(\d\d)([a-z]*)-(\d+)-(\w+)", str(rule))
    if not m:
        return str(rule)
    hour, minute, sun, days, action = m.groups()
    when = "selon le soleil" if sun else f"{int(hour)}h{minute}"
    which = "tous les jours" if len(set(days)) == 7 else ", ".join(DAYS[int(d)] for d in days if int(d) < 7)
    return f"{when} : {({'on': 'marche', 'off': 'arrêt'}).get(action, action)}, {which}"


def electric(power, reactive, voltage, pf, current=None) -> dict:
    """Complète les grandeurs que l'appareil ne donne pas : S = √(P² + Q²), I = S / U."""
    apparent = None
    if power is not None and reactive is not None:
        apparent = (power ** 2 + reactive ** 2) ** 0.5
    if current is None and apparent is not None and voltage:
        current = apparent / voltage
    return {"power": number(power), "reactive": number(reactive), "voltage": number(voltage),
            "pf": number(abs(pf)) if pf is not None else None, "apparent": number(apparent),
            "current": number(current)}


def _gen2(status, settings):
    out = []
    for key, s in sorted(status.items()):
        comp, _, idx = key.partition(":")
        if not idx.isdigit() or not isinstance(s, dict):
            continue
        n, own = int(idx), dig(settings, key, "name")
        conf = settings.get(key) if isinstance(settings.get(key), dict) else {}
        measures = {"power": number(s.get("apower")), "voltage": number(s.get("voltage")),
                    "current": number(s.get("current")), "pf": number(s.get("pf")), "freq": number(s.get("freq")),
                    "energy": number(dig(s, "aenergy", "total")), "returned": number(dig(s, "ret_aenergy", "total"))}
        if comp == "switch":
            out.append((comp, n, "switch", own, ["on", "off"], {
                "on": s.get("output"), "auto_off": conf.get("auto_off_delay") if conf.get("auto_off") else None,
                "overpower": True if "overpower" in (s.get("errors") or []) else None, **measures}))
        elif comp == "cover":
            caps = ["open", "close", "stop"] + (["position"] if s.get("pos_control") else [])
            position = s.get("current_pos")
            if position is None:
                position = {"open": 100, "closed": 0}.get(s.get("state"))
            out.append((comp, n, "cover", own, caps,
                        {"position": position, "moving": s.get("state") in ("opening", "closing"),
                         "target": s["target_pos"] if number(s.get("target_pos")) is not None else {"opening": 100, "closing": 0}.get(s.get("state")),
                         **measures}))
        elif comp in ("light", "rgb", "rgbw", "cct"):
            out.append((comp, n, "light", own, ["on", "off", "brightness"],
                        {"on": s.get("output"), "brightness": number(s.get("brightness")), **measures}))
        elif comp == "pm1":
            out.append((comp, n, "meter", own, [], measures))
        elif comp == "em":
            total = status.get(f"emdata:{n}") or {}
            out.append((comp, n, "meter", own, [], {
                "power": number(s.get("total_act_power")), "voltage": number(s.get("a_voltage")),
                "current": number(s.get("total_current")), "apparent": number(s.get("total_aprt_power")),
                "freq": number(s.get("a_freq")), "energy": number(total.get("total_act")),
                "returned": number(total.get("total_act_ret"))}))
        elif comp == "em1":
            total = status.get(f"em1data:{n}") or {}
            out.append((comp, n, "meter", own, [], {
                "power": number(s.get("act_power")), "voltage": number(s.get("voltage")),
                "current": number(s.get("current")), "apparent": number(s.get("aprt_power")),
                "pf": number(s.get("pf")), "freq": number(s.get("freq")),
                "energy": number(total.get("total_act_energy")), "returned": number(total.get("total_act_ret_energy"))}))
        elif comp == "temperature":
            out.append((comp, n, "sensor", own, [], {"temperature": number(s.get("tC"))}))
        elif comp == "humidity":
            out.append((comp, n, "sensor", own, [], {"humidity": number(s.get("rh"))}))
    return out


def _gen1(status, settings):
    out = []
    meters = status.get("meters") or []

    def item(section, n):
        items = settings.get(section)
        return items[n] if isinstance(items, list) and n < len(items) and isinstance(items[n], dict) else {}

    def measures(n):
        m = meters[n] if n < len(meters) else {}
        total = number(m.get("total"))
        return {"power": number(m.get("power")), "voltage": number(m.get("voltage") or status.get("voltage")),
                "energy": round(total / 60, 1) if total is not None else None}  # compté en watt-minutes

    relays, rollers = status.get("relays") or [], status.get("rollers") or []
    if rollers and (settings.get("mode") == "roller" or not relays):
        for n, r in enumerate(rollers):
            caps = ["open", "close", "stop"] + (["position"] if r.get("positioning") else [])
            position = r.get("current_pos") if r.get("positioning") else None
            out.append(("cover", n, "cover", item("rollers", n).get("name"), caps,
                        {**measures(n), "position": position, "moving": r.get("state") in ("open", "close"),
                         "target": {"open": 100, "close": 0}.get(r.get("state")),
                         "power": number(r.get("power"))}))
    else:
        for n, r in enumerate(relays):
            conf = item("relays", n)
            rules = conf.get("schedule_rules") or []
            out.append(("switch", n, "switch", conf.get("name"), ["on", "off"], {
                "on": r.get("ison"), **measures(n), "auto_off": conf.get("auto_off") or None,
                "auto_on": conf.get("auto_on") or None, "overpower": r.get("overpower") or None,
                "timer": r.get("timer_remaining") or None,
                "max_amps": 2 if len(status.get("emeters") or []) == 2 else None,  # Shelly EM : contacteur seulement
                "schedule": [rule_text(x) for x in rules] if conf.get("schedule") and rules else None}))
    for n, light in enumerate(status.get("lights") or []):
        level = light.get("gain") if light.get("mode") == "color" else light.get("brightness")
        out.append(("light", n, "light", item("lights", n).get("name"), ["on", "off", "brightness"],
                    {"on": light.get("ison"), "brightness": number(level), **measures(n)}))
    for n, m in enumerate(status.get("emeters") or []):
        if m.get("is_valid") is False:
            continue
        out.append(("emeter", n, "meter", item("emeters", n).get("name"), [], {
            **electric(m.get("power"), m.get("reactive"), m.get("voltage"), m.get("pf"), m.get("current")),
            "energy": number(m.get("total")), "returned": number(m.get("total_returned"))}))
    if not out and meters:
        out = [("em", n, "meter", None, [], measures(n)) for n in range(len(meters))]
    if isinstance(tmp := status.get("tmp"), dict) and tmp.get("tC") is not None:
        hum = status.get("hum") if isinstance(status.get("hum"), dict) else {}
        out.append(("temperature", 0, "sensor", None, [],
                    {"temperature": number(tmp.get("tC")), "humidity": number(hum.get("value"))}))
    return out


def read_history(text: str) -> dict[str, float]:
    rows = csv.reader(text.splitlines())
    header = next(rows, [])
    if len(header) < 2 or not header[0].startswith("Date/time UTC") or "energy" not in header[1].lower():
        raise ProviderError("Le Shelly est occupé par un autre transfert.")
    hours: dict[str, float] = {}
    for row in rows:
        try:
            ts = datetime.strptime(row[0], "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp()
            wh = float(row[1])
        except (ValueError, IndexError):
            continue
        key = hour_key(ts)
        hours[key] = round(hours.get(key, 0) + wh, 2)
    return hours


class ShellyBase(Provider):
    interval = 5.0

    def __init__(self, config: dict, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(config)
        self._devices: list[dict] = []
        self._boxes: list[dict] = []
        self.http = httpx.AsyncClient(timeout=12, transport=transport)

    def devices(self) -> list[dict]:
        return self._devices

    def boxes(self) -> list[dict]:
        return self._boxes

    async def close(self) -> None:
        await self.http.aclose()


class ShellyCloud(ShellyBase):
    def __init__(self, config, transport=None):
        super().__init__(config, transport)
        self.base = f"https://{config['server']}"
        self.ids = [i for i in config.get("device_ids", "").replace(",", " ").lower().split() if i]
        self.settings: dict[str, dict] = {}
        self.models: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def _post(self, path: str, *, form: dict | None = None, body: dict | None = None):
        key = self.config["auth_key"]
        async with self._lock:  # Shelly accepte une requête par seconde
            await asyncio.sleep(max(0.0, self._last + 1.1 - time.monotonic()))
            try:
                if form is not None:
                    r = await self.http.post(self.base + path, data={**form, "auth_key": key})
                else:
                    r = await self.http.post(self.base + path, params={"auth_key": key}, json=body)
            except httpx.HTTPError:  # sans « from » : l'URL contient la clé
                raise ProviderError("Le cloud Shelly ne répond pas. Vérifiez l'adresse du serveur.") from None
            finally:
                self._last = time.monotonic()
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code == 401 or (isinstance(data, dict) and "invalid_token" in (data.get("errors") or {})):
            raise AuthError("Shelly a refusé la clé. Elle change quand vous changez de mot de passe, "
                            "et doit correspondre au serveur indiqué.")
        if r.status_code == 429:
            raise ProviderError("Shelly limite le nombre de requêtes, nouvel essai plus tard.")
        if r.status_code != 200:
            code = data.get("error") if isinstance(data, dict) else None
            if code == "DEVICE_TIMED_OUT_COMMAND":
                raise Unconfirmed("Le Shelly n'a pas répondu à la commande.")
            raise ProviderError({"DEVICE_OFFLINE": "Ce Shelly est hors ligne."}.get(
                code, f"Shelly a répondu une erreur ({code or r.status_code})."))
        return data

    async def _get_v2(self, ids: list[str], select: list[str]) -> list[dict]:
        result = []
        for i in range(0, len(ids), 10):
            data = await self._post("/v2/devices/api/get", body={"ids": ids[i:i + 10], "select": select})
            result += data if isinstance(data, list) else []
        return result

    async def _statuses(self) -> dict[str, tuple[bool, dict]]:
        if self.ids:
            found = await self._get_v2(self.ids, ["status"])
            self.models |= {d["id"]: d.get("code") or "" for d in found}
            return {d["id"]: (bool(d.get("online")), d.get("status") or {}) for d in found}
        # Seule façon de découvrir les appareils ; l'API v2 exige de connaître leurs identifiants.
        data = await self._post("/device/all_status", form={})
        statuses = dig(data, "data", "devices_status")
        if not isinstance(statuses, dict):
            raise ProviderError("Shelly n'a pas renvoyé la liste des appareils. "
                                "Indiquez leurs identifiants dans le formulaire.")
        return {i: (dig(s, "cloud", "connected") is not False, s) for i, s in statuses.items()
                if isinstance(s, dict)}

    async def connect(self) -> None:
        statuses = await self._statuses()
        try:
            for d in await self._get_v2(list(statuses), ["settings"]):
                self.settings[d["id"]] = d.get("settings") or {}
                self.models[d["id"]] = d.get("code") or d.get("type") or ""
        except AuthError:
            raise
        except ProviderError:
            pass  # on perd seulement les noms, modifiables dans l'application
        self._read(statuses)

    def _read(self, statuses) -> None:
        self._devices = [d for i, (online, s) in statuses.items()
                         for d in parse(i, self.models.get(i) or s.get("code") or "", online, s,
                                        self.settings.get(i, {}))]
        self._boxes = [box_info(i, self.models.get(i) or s.get("code") or "", online, s, self.settings.get(i, {}))
                       for i, (online, s) in statuses.items()]

    async def poll(self) -> None:
        self._read(await self._statuses())

    async def execute(self, commands) -> None:
        for native, action, value in commands:
            box, comp, channel = native.rsplit("/", 2)
            body: dict = {"id": box, "channel": int(channel)}
            if comp == "cover":
                body["position"] = value if action == "position" else action
                path = "cover"
            elif comp == "switch":
                body["on"] = action == "on"
                path = "switch"
            else:
                body["on"] = action != "off"
                if action == "brightness":
                    body["brightness"] = value
                path = "light"
            await self._post(f"/v2/devices/api/set/{path}", body=body)


class ShellyLocal(ShellyBase):
    interval = 3.0

    def __init__(self, config, transport=None):
        super().__init__(config, transport)
        self.base = f"http://{config['host']}"
        self.info: dict = {}
        self._reading = False  # historique en cours de lecture
        self.settings: dict = {}

    @property
    def gen1(self) -> bool:
        return "gen" not in self.info

    async def _call(self, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        auth = None
        if pw := self.config.get("password"):
            user = self.config.get("username") or "admin"
            auth = httpx.BasicAuth(user, pw) if self.gen1 else httpx.DigestAuth("admin", pw)
        try:
            if body is not None:
                r = await self.http.post(self.base + path, json=body, auth=auth)
            else:
                r = await self.http.get(self.base + path, params=params, auth=auth)
        except httpx.HTTPError as e:
            raise ProviderError(f"Le Shelly {self.config['host']} ne répond pas sur le réseau local.") from e
        if r.status_code == 401:
            raise AuthError("Ce Shelly est protégé : mot de passe absent ou incorrect.")
        if r.status_code != 200:
            raise ProviderError(f"Le Shelly a refusé la demande ({r.status_code}).")
        try:
            data = r.json()
        except ValueError:
            raise ProviderError("Cette adresse ne répond pas comme un Shelly.") from None
        # Les ordres de volet Gen2 répondent simplement « null ».
        return data if isinstance(data, dict) else {}

    async def connect(self) -> None:
        r = await self._call_info()
        if "mac" not in r:
            raise ProviderError("Cette adresse ne répond pas comme un Shelly.")
        self.info = r
        self.settings = await self._call("/settings" if self.gen1 else "/rpc/Shelly.GetConfig")
        await self.poll()

    async def _call_info(self) -> dict:
        # /shelly est public sur toutes les générations
        try:
            r = await self.http.get(f"{self.base}/shelly")
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise ProviderError(f"Pas de Shelly joignable à l'adresse {self.config['host']}. "
                                "Vérifiez qu'il est sous tension, connecté au Wi-Fi, et que son adresse n'a pas changé.") from e
        return data if isinstance(data, dict) else {}

    async def poll(self) -> None:
        if self._reading:
            return  # un boîtier Gen1 supporte mal plusieurs lectures à la fois
        status = await self._call("/status" if self.gen1 else "/rpc/Shelly.GetStatus")
        model = self.info.get("app") or self.info.get("model") or self.info.get("type") or ""
        box = self.info["mac"].lower()
        self._devices = parse(box, model, True, status, self.settings)
        self._boxes = [box_info(box, model, True, status, self.settings, self.info.get("ver"))]

    async def history(self) -> dict[str, dict[str, float]]:
        """Les compteurs EM gardent une mesure toutes les 10 minutes.
        Le fichier doit être lu jusqu'au bout : une lecture interrompue bloque les suivantes."""
        self._reading = True
        try:
            return await self._history()
        finally:
            self._reading = False

    async def _history(self) -> dict[str, dict[str, float]]:
        result = {}
        for d in self._devices:
            if "/emeter/" not in d["id"]:
                continue
            channel = d["id"].rsplit("/", 1)[1]
            user = self.config.get("username") or "admin"
            auth = httpx.BasicAuth(user, pw) if (pw := self.config.get("password")) else None
            try:
                r = await self.http.get(f"{self.base}/emeter/{channel}/em_data.csv", auth=auth,
                                        timeout=httpx.Timeout(15, read=60))
            except httpx.HTTPError as e:
                raise ProviderError("Historique du Shelly illisible pour l'instant.") from e
            result[d["id"]] = read_history(r.text)
            await asyncio.sleep(3)
        return result

    async def execute(self, commands) -> None:
        for native, action, value in commands:
            _, comp, channel = native.rsplit("/", 2)
            if self.gen1:
                await self._gen1(comp, channel, action, value)
            else:
                await self._gen2(comp, int(channel), action, value)

    async def _gen1(self, comp, channel, action, value):
        if comp == "cover":
            params = {"go": "to_pos", "roller_pos": value} if action == "position" else {"go": action}
            await self._call(f"/roller/{channel}", params=params)
        elif comp == "switch":
            await self._call(f"/relay/{channel}", params={"turn": action})
        else:
            params = {"turn": "off" if action == "off" else "on"}
            if action == "brightness":
                color = self.settings.get("mode") == "color"
                params["gain" if color else "brightness"] = value
            # Les ampoules, RGBW2 et variateurs n'ont pas tous la même route.
            route = "light"
            if self.info.get("type") == "SHRGBW2":
                route = "color" if self.settings.get("mode") == "color" else "white"
            await self._call(f"/{route}/{channel}", params=params)

    async def _gen2(self, comp, channel, action, value):
        if comp == "cover":
            method = {"open": "Cover.Open", "close": "Cover.Close", "stop": "Cover.Stop",
                      "position": "Cover.GoToPosition"}[action]
            body = {"id": channel} | ({"pos": value} if action == "position" else {})
        else:
            prefix = {"switch": "Switch", "light": "Light"}.get(comp, comp.upper())
            method, body = f"{prefix}.Set", {"id": channel, "on": action != "off"}
            if action == "brightness":
                body["brightness"] = value
        await self._call(f"/rpc/{method}", body=body)
