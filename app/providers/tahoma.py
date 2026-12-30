"""TaHoma, par le cloud Somfy ou par l'API locale (mode développeur) de la box."""
import asyncio
import re
import socket
import time

import aiohttp
from aiohttp.abc import AbstractResolver
from pyoverkiz.auth.credentials import LocalTokenCredentials, UsernamePasswordCredentials
from pyoverkiz.client import OverkizClient
from pyoverkiz.enums import Server
from pyoverkiz.exceptions import (
    BadCredentialsError, BaseOverkizError, InvalidTokenError, MaintenanceError,
    ResourceAccessDeniedError, TooManyAttemptsBannedError, TooManyRequestsError,
    UnknownUserError,
)
from pyoverkiz.models import Action, Command
from pyoverkiz.utils import create_local_server_config

from .base import AuthError, ChoiceNeeded, Provider, ProviderError

COVERS = {
    "RollerShutter", "ExteriorScreen", "ExteriorVenetianBlind", "Screen", "VenetianBlind",
    "Awning", "Curtain", "SwingingShutter", "AdjustableSlatsRollerShutter", "Pergola",
    "Shutter", "Window",
}
KINDS = {**dict.fromkeys(COVERS, "cover"), "Gate": "gate", "GarageDoor": "gate",
         "DoorLock": "lock", "Light": "light", "OnOff": "switch"}

# action -> commandes Overkiz possibles, par ordre de préférence
COMMANDS = {
    "open": ("open", "deploy", "up"), "close": ("close", "undeploy", "down"),
    "stop": ("stop",), "my": ("my",), "cycle": ("cycle",),
    "position": ("setClosure", "setDeployment"),
    "on": ("on",), "off": ("off",), "brightness": ("setIntensity",),
    "lock": ("lock",), "unlock": ("unlock",),
}


class BoxResolver(AbstractResolver):
    """Le certificat de la box est au nom gateway-<PIN>.local, introuvable depuis Docker :
    on associe ce nom à l'adresse IP, ce qui garde la vérification du certificat."""

    def __init__(self, ip: str):
        self.ip = ip

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": self.ip, "port": port, "family": socket.AF_INET,
                 "proto": 0, "flags": socket.AI_NUMERICHOST}]

    async def close(self):
        pass


def explain(e: Exception) -> ProviderError:
    if isinstance(e, ProviderError):
        return e
    if isinstance(e, TooManyAttemptsBannedError):
        return AuthError("Somfy a bloqué temporairement ce compte (trop d'essais). Attendez avant de réessayer.")
    if isinstance(e, (BadCredentialsError, InvalidTokenError, UnknownUserError, ResourceAccessDeniedError)):
        return AuthError("TaHoma a refusé ces identifiants.")
    if isinstance(e, TooManyRequestsError):
        return ProviderError("Somfy limite le nombre de requêtes, nouvel essai plus tard.")
    if isinstance(e, MaintenanceError):
        return ProviderError("Les serveurs Somfy sont en maintenance.")
    if isinstance(e, aiohttp.ClientConnectorCertificateError):
        return ProviderError("Le certificat de la box ne correspond pas : vérifiez le code PIN.")
    if isinstance(e, (TimeoutError, aiohttp.ClientError, OSError)):
        return ProviderError("TaHoma ne répond pas. Vérifiez le réseau, l'adresse IP et le mode développeur.")
    return ProviderError(f"Erreur TaHoma ({type(e).__name__}).")


def pick(commands, action: str) -> str | None:
    return next((c for c in COMMANDS[action] if c in commands), None)


def to_command(commands, action: str, value: int | None) -> Command:
    name = pick(commands, action) if action in COMMANDS else None
    if name is None:
        raise ProviderError("Cet appareil ne sait pas faire cette action.")
    if action in ("position", "brightness"):
        # Overkiz compte la fermeture, l'application compte l'ouverture.
        return Command(name=name, parameters=[100 - value if name == "setClosure" else value])
    return Command(name=name)


def normalize(device, rooms: dict[str, str]) -> dict | None:
    ui = str(device.ui_class)
    kind = KINDS.get(ui) or ("sensor" if ui.endswith("Sensor") else None)
    if kind is None:
        return None

    def value(*names):
        for n in names:
            if n in device.states and device.states[n].value is not None:
                return device.states[n].value
        return None

    state: dict = {}
    closure = value("core:ClosureState")
    deployment = value("core:DeploymentState")
    if closure is not None:
        state["position"] = 100 - round(closure)
    elif deployment is not None:
        state["position"] = round(deployment)
    elif (oc := value("core:OpenClosedState", "core:OpenClosedPedestrianState")) in ("open", "closed"):
        state["position"] = 100 if oc == "open" else 0
    if (moving := value("core:MovingState")) is not None:
        state["moving"] = bool(moving)
    for key, name in (("target", "core:TargetClosureState"), ("favorite", "core:Memorized1PositionState")):
        if kind == "cover" and closure is not None and isinstance(v := value(name), (int, float)) and 0 <= v <= 100:
            state[key] = 100 - round(v)
    if (on := value("core:OnOffState")) is not None:
        state["on"] = on == "on"
    for key, name in (("brightness", "core:LightIntensityState"), ("temperature", "core:TemperatureState"),
                      ("humidity", "core:RelativeHumidityState"), ("luminance", "core:LuminanceState"),
                      ("power", "core:ElectricPowerConsumptionState")):
        if isinstance(v := value(name), (int, float)):
            state[key] = round(v, 1)
    if (locked := value("core:LockedUnlockedState")) is not None:
        state["locked"] = locked == "locked"
    if (contact := value("core:ContactState")) is not None:
        state["contact"] = contact
    if (motion := value("core:OccupancyState")) is not None:
        state["motion"] = motion == "personInside"

    commands = device.definition.commands
    caps = [] if kind == "sensor" else [a for a in COMMANDS if pick(commands, a)]
    if "open" in caps and "cycle" in caps:
        caps.remove("cycle")
    return {
        "id": device.device_url, "name": device.label, "room": rooms.get(device.place_oid or "", ""),
        "kind": kind, "model": str(device.widget), "group": device.device_url.split("#")[0],
        "available": device.available, "caps": caps, "state": state,
    }


class Tahoma(Provider):
    def __init__(self, config: dict):
        super().__init__(config)
        self.local = config["type"] == "tahoma_local"
        self.client: OverkizClient | None = None
        self.rooms: dict[str, str] = {}
        self._scenes: list[dict] = []
        self._fast_until = 0.0
        self._stale = False
        self._changed: dict[str, float] = {}

    @property
    def interval(self) -> float:
        return 2.0 if self.local or time.monotonic() < self._fast_until else 10.0

    async def connect(self) -> None:
        c = self.config
        if self.local:
            pin = re.sub(r"\s", "", c["pin"])
            session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=BoxResolver(c["host"])),
                timeout=aiohttp.ClientTimeout(total=15))
            self.client = OverkizClient(
                server=create_local_server_config(host=f"gateway-{pin}.local:8443"),
                credentials=LocalTokenCredentials(c["token"]), session=session)
        else:
            self.client = OverkizClient(
                server=Server.SOMFY,
                credentials=UsernamePasswordCredentials(c["username"], c["password"]))
        try:
            async with asyncio.timeout(60):
                await self.client.login(register_event_listener=False)
                if not self.local:
                    await self._choose_site()
                setup = await self.client.get_setup()
                await self.client.register_event_listener()
        except (Exception, asyncio.CancelledError) as e:
            await self.close()
            if isinstance(e, asyncio.CancelledError):
                raise
            raise explain(e) from e
        self._read_rooms(setup.root_place)
        try:
            async with asyncio.timeout(15):
                groups = await self.client.get_action_groups()
            self._scenes = [{"id": g.oid, "name": g.label or "Scénario"} for g in groups]
        except Exception:  # les scénarios ne sont pas garantis en local
            self._scenes = []

    async def _choose_site(self) -> None:
        if wanted := self.config.get("gateway"):
            self.client.select_gateway(wanted)
        elif self.client.selected_gateway is None:
            sites = await self.client.discover_gateways()
            if not sites:
                raise ProviderError("Aucune box TaHoma sur ce compte Somfy.")
            raise ChoiceNeeded([{"id": s.gateway_id, "name": s.label or s.gateway_id} for s in sites])

    def _read_rooms(self, place) -> None:
        self.rooms = {}
        todo = list(place.sub_places) if place else []
        while todo:
            p = todo.pop()
            self.rooms[p.oid] = p.label
            todo.extend(p.sub_places)

    async def poll(self) -> None:
        try:
            async with asyncio.timeout(30):
                if self._stale:  # des événements ont pu être perdus pendant la coupure
                    await self.client.get_devices(refresh=True)
                    self._stale = False
                events = await self.client.fetch_events()
        except Exception as e:
            self._stale = True
            raise explain(e) from e
        by_url = {d.device_url: d for d in self.client.devices}
        for event in events:
            device = by_url.get(getattr(event, "device_url", None))
            if device is None:
                continue
            name = str(event.name)
            if name == "DeviceAvailableEvent":
                device.available = True
            elif name == "DeviceUnavailableEvent":
                device.available = False
            for state in getattr(event, "device_states", None) or []:
                if state.name == "core:MovingState":
                    old = device.states[state.name].value if state.name in device.states else None
                    if old != state.value:
                        self._changed[device.device_url] = event.timestamp / 1000 if event.timestamp else time.time()
                device.states[state.name] = state

    def devices(self) -> list[dict]:
        if not self.client:
            return []
        return [{**d, "changed": self._changed.get(d["id"])} for x in self.client.devices if (d := normalize(x, self.rooms))]

    def scenes(self) -> list[dict]:
        return self._scenes

    async def execute(self, commands) -> None:
        by_url = {d.device_url: d for d in self.client.devices}
        actions: dict[str, Action] = {}
        for url, action, value in commands:
            command = to_command(by_url[url].definition.commands, action, value)
            actions.setdefault(url, Action(device_url=url, commands=[])).commands.append(command)
        await self._send(self.client.execute_action_group(actions=list(actions.values()), label="Domotique"))

    async def run_scene(self, scene_id: str) -> None:
        await self._send(self.client.execute_persisted_action_group(scene_id))

    async def _send(self, call) -> None:
        try:
            async with asyncio.timeout(25):
                await call
        except Exception as e:
            raise explain(e) from e
        self._fast_until = time.monotonic() + 60

    async def close(self) -> None:
        if self.client:
            client, self.client = self.client, None
            try:
                async with asyncio.timeout(5):
                    await client.close()
            except (BaseOverkizError, aiohttp.ClientError, TimeoutError, OSError):
                pass
            finally:
                await client.session.close()
