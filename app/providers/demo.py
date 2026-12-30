"""Maison fictive : permet d'essayer l'application sans compte."""
import math
import time

from ..energy import hour_key
from .base import Provider

IO = ["open", "close", "stop", "my", "position"]


def _d(id, name, room, kind, caps, model="Démo", box=None, **state):
    d = {"id": id, "name": name, "room": room, "kind": kind, "caps": caps, "model": model,
         "group": box or id, "available": True, "state": state}
    return d


class Demo(Provider):
    interval = 1.0

    def __init__(self, config):
        super().__init__(config)
        sw = ["on", "off"]
        self._devices = [
            _d("v1", "Volet baie vitrée", "Salon", "cover", IO, position=100, moving=False),
            _d("v2", "Volet fenêtre", "Salon", "cover", IO, position=40, moving=False),
            _d("l1", "Lampadaire", "Salon", "light", [*sw, "brightness"], on=True, brightness=60),
            _d("v3", "Volet", "Chambre", "cover", ["open", "close", "stop", "my"], "RTS"),
            _d("l2", "Plafonnier", "Chambre", "light", sw, on=False),
            _d("t1", "Température", "Chambre", "sensor", [], temperature=19.5),
            _d("g1", "Portail", "Extérieur", "gate", ["open", "close", "stop"], position=0, moving=False),
            _d("s1", "Plan de travail", "Cuisine", "light", sw, "Shelly Plus 2PM", "demo-2pm",
               on=True, power=0, voltage=231.4, energy=1840),
            _d("s2", "Prise cafetière", "Cuisine", "switch", sw, "Shelly Plus 2PM", "demo-2pm",
               on=False, power=0, voltage=231.4, energy=9210),
            _d("m1", "Maison", "", "meter", [], "Shelly EM", "demo-em", power=704.4, voltage=236.4, current=3.02,
               pf=0.99, reactive=-111.5, apparent=713.2, energy=2268794.0, returned=0),
            _d("m2", "Chauffe-eau", "", "meter", [], "Shelly EM", "demo-em", power=140.3, voltage=236.4, current=0.72,
               pf=0.82, reactive=-96.5, apparent=170.3, energy=357284.0, returned=0),
            _d("s3", "Relais Shelly EM", "", "switch", sw, "Shelly EM", "demo-em", on=False, auto_off=18000,
               schedule=["23h30 : marche, tous les jours"]),
        ]
        self._load = {"s1": 38.5, "s2": 912.0}
        self._target: dict[str, int] = {}
        self._real: dict[str, int] = {}
        self._refresh()

    def _refresh(self):
        for d in self._devices:
            if d["id"] in self._load:
                d["state"]["power"] = self._load[d["id"]] if d["state"]["on"] else 0

    def devices(self):
        return self._devices

    def boxes(self):
        return [{"id": "demo-em", "name": "Shelly EM", "model": "Shelly EM", "online": True, "wifi": -42, "cloud": True,
                 "uptime": 32001, "firmware": "1.13.0", "update": "1.14.0"},
                {"id": "demo-2pm", "name": "Shelly cuisine", "model": "Shelly Plus 2PM", "online": True, "wifi": -71,
                 "cloud": False, "uptime": 900000, "firmware": "1.4.4", "chip": 46.2}]

    async def history(self):
        now = time.time() // 3600 * 3600
        return {key: {hour_key(now - 3600 * h): round(size * (1.4 + math.sin(h / 3.8) + 0.4 * math.sin(h / 60)), 1)
                      for h in range(24 * 100)} for key, size in (("m1", 420), ("m2", 130))}

    def scenes(self):
        return [{"id": "nuit", "name": "Bonne nuit"}, {"id": "reveil", "name": "Réveil"}]

    async def poll(self):
        for d in self._devices:
            if (goal := self._target.get(d["id"])) is None:
                continue
            pos = self._real.setdefault(d["id"], d["state"]["position"])
            self._real[d["id"]] = pos = pos + max(-7, min(7, goal - pos))
            d["state"]["moving"] = pos != goal
            if d["id"] != "v2" or pos == goal:  # comme beaucoup de volets, v2 ne dit rien avant l'arrivée
                d["state"]["position"] = pos
            if pos == goal:
                del self._target[d["id"]], self._real[d["id"]]

    async def execute(self, commands):
        by_id = {d["id"]: d for d in self._devices}
        for native, action, value in commands:
            state = by_id[native]["state"]
            if action in ("on", "off"):
                state["on"] = action == "on"
            elif action == "brightness":
                state.update(on=value > 0, brightness=value)
            elif action == "stop":
                self._target.pop(native, None)
                if native in self._real:
                    state["position"] = self._real.pop(native)
                if "moving" in state:
                    state["moving"] = False
            elif "position" in state:
                self._target[native] = {"open": 100, "close": 0, "my": 30}.get(action, value)
                state["moving"] = True
        self._refresh()

    async def run_scene(self, scene_id):
        up = scene_id == "reveil"
        await self.execute([(v, "open" if up else "close", None) for v in ("v1", "v2", "v3")]
                           + ([] if up else [(x, "off", None) for x in ("l1", "l2", "s1", "s2")]))
