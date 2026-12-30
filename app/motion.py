"""Suit les volets pendant leur trajet.

Beaucoup de volets ne donnent leur position qu'à l'arrivée. On l'estime donc entre-temps d'après la durée
de leurs trajets précédents, apprise pour chacun dans chaque sens, puis la vraie position reprend la main."""
from .store import Store

USUAL = 20.0      # secondes pour un trajet complet, tant qu'aucun n'a été mesuré
REACTION = 1.5    # entre la commande et le démarrage du moteur
NEAR = 3          # certains volets s'arrêtent à 1 ou 2 % de la position demandée


class Motion:
    def __init__(self, store: Store):
        self.store = store
        self.runs: dict[str, dict] = {}
        self.seen: dict[str, float] = {}  # dernière position annoncée

    @property
    def known(self) -> dict[str, dict]:
        return self.store.data.setdefault("travel", {})

    def _full(self, key: str, run: dict) -> float:
        way = "up" if run["to"] > run["from"] else "down"
        return self.known.get(key, {}).get(way, USUAL)

    def _at(self, key: str, run: dict, now: float) -> float:
        """Position estimée. Elle attend un peu avant le but, que seul l'appareil peut confirmer."""
        gap = run["to"] - run["from"]
        done = max(0, min(run["ended"] or now, now) - run["start"]) * 100 / self._full(key, run)
        return run["from"] + (1 if gap > 0 else -1) * min(abs(gap) * .97, done)

    def _begin(self, origin: float, to: float, start: float) -> dict:
        return {"from": origin, "to": to, "start": start, "moved": False, "ended": None, "stopped": False,
                "asked": start, "origin": origin, "since": start, "clean": True}

    def command(self, key: str, state: dict, action: str, value: int | None, now: float) -> None:
        position, run = state.get("position"), self.runs.get(key)
        if position is None:
            return
        if run:
            position = self._at(key, run, now)
        if action == "stop":
            if run and not run["ended"]:
                run.update(ended=now, stopped=True)
            return
        to = {"open": 100, "close": 0, "my": state.get("favorite")}.get(action, value)
        if to is None or abs(to - position) < 1:
            self.runs.pop(key, None)
            return
        self.runs[key] = {**self._begin(position, to, now + REACTION), "asked": now, "clean": run is None}
        self.seen[key] = state["position"]

    def cancel(self, key: str) -> None:
        self.runs.pop(key, None)

    def observe(self, key: str, state: dict, changed: float | None, now: float) -> dict | None:
        """À chaque lecture de l'état. Renvoie le trajet en cours : position, but, secondes restantes."""
        position, moving, target = state.get("position"), state.get("moving"), state.get("target")
        if position is None:
            return None
        news = position != self.seen.get(key, position)
        self.seen[key] = position
        run = self.runs.get(key)
        when = changed if changed and now - 15 < changed <= now else now
        if run is None:
            if not moving or target is None or abs(target - position) <= NEAR:
                return None
            run = self.runs[key] = self._begin(position, target, when)  # télécommande murale, scénario…
        if moving and not run["moved"] and not run["ended"]:
            run["moved"] = True
            run["start"] = run["since"] = max(run["asked"], when) if when >= run["asked"] - 5 else run["start"]
        if moving and target is not None and abs(target - run["to"]) > NEAR and not run["ended"] and now - run["asked"] > 4:
            here = self._at(key, run, now)
            run.update({"from": here, "to": target, "start": now, "clean": False})
        if moving is False and run["moved"] and not run["ended"]:
            run["ended"] = max(when, run["start"])
        if news:
            arrived = abs(position - run["to"]) <= NEAR
            if arrived and not moving:
                self._learn(key, run, run["ended"] or now)
            if run["ended"] or arrived or moving is None:
                del self.runs[key]
                return None
            run.update({"from": position, "start": now})  # l'appareil donne sa position en route
        lasting = abs(run["to"] - run["from"]) * self._full(key, run) / 100
        if run["ended"] and now - run["ended"] > 6 or now - run["start"] > lasting * 2 + 20 \
                or moving is False and not run["moved"] and now - run["asked"] > 12:
            del self.runs[key]  # pas de nouvelle : on revient à ce que dit l'appareil
            return None
        here, aim = self._at(key, run, now), run["from"] + (run["to"] - run["from"]) * .97
        left = 0 if run["ended"] else abs(aim - here) * self._full(key, run) / 100 + max(0, run["start"] - now)
        return {"at": round(here, 1), "aim": round(here if run["ended"] else aim, 1), "left": round(left, 2),
                "way": None if run["ended"] else "open" if run["to"] > run["from"] else "close"}

    def _learn(self, key: str, run: dict, end: float) -> None:
        gap = run["to"] - run["origin"]
        if not run["clean"] or run["stopped"] or not run["moved"] or abs(gap) < 30:
            return
        full, way = (end - run["since"]) * 100 / abs(gap), "up" if gap > 0 else "down"
        if not 4 <= full <= 180:
            return
        old = self.known.get(key, {}).get(way)
        full = round(full if old is None else (old + full) / 2, 1)
        if old is None or abs(full - old) > .5:
            self.known.setdefault(key, {})[way] = full
            self.store.save()
