"""Relevé d'énergie : une case par heure, en heure locale, en Wh.

Deux sources : la différence entre deux lectures du compteur, et l'historique enregistré
par l'appareil lui-même quand il en a un (il fait alors autorité sur les heures passées)."""
import calendar
import os
import time
from collections import deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .db import Db

TZ = ZoneInfo(os.environ.get("TZ") or "Europe/Paris")
GAP = 900  # au-delà, on ne sait plus à quelle heure attribuer l'énergie


def hour_key(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%dT%H")


class Energy:
    def __init__(self, folder: str):
        self.db = Db(folder)
        self.db.take_over("energie", "energie.json")
        self.data: dict[str, dict] = self.db.read("energie") or {}
        self.live: dict[str, deque] = {}
        self._saved = time.time()

    def observe(self, key: str, state: dict, now: float | None = None) -> None:
        now = now or time.time()
        if (power := state.get("power")) is not None:
            live = self.live.setdefault(key, deque(maxlen=360))
            if not live or now - live[-1][0] >= 10:
                live.append((round(now), power))
        if (total := state.get("energy")) is None:
            return
        entry = self.data.setdefault(key, {"hours": {}, "last": None})
        last, entry["last"] = entry["last"], [now, total]
        if last and 0 <= total - last[1] and now - last[0] <= GAP:
            hour = hour_key(now)
            entry["hours"][hour] = round(entry["hours"].get(hour, 0) + total - last[1], 2)

    def merge_totals(self, key: str, name: str, values: dict[str, float]) -> None:
        """Totaux par jour (« days ») ou par mois (« months ») fournis par le cloud."""
        if values:
            entry = self.data.setdefault(key, {"hours": {}, "last": None})
            entry.setdefault(name, {}).update(values)

    def merge(self, key: str, hours: dict[str, float]) -> None:
        if not hours:
            return
        entry = self.data.setdefault(key, {"hours": {}, "last": None})
        newest = max(hours)
        for hour, wh in hours.items():
            # La dernière heure de l'appareil est encore incomplète.
            entry["hours"][hour] = max(wh, entry["hours"].get(hour, 0)) if hour == newest else wh

    def maybe_save(self) -> None:
        if time.time() - self._saved > 300:
            self.save()

    def save(self) -> None:
        self._saved = time.time()
        self.db.write("energie", self.data)

    def adopt(self, old: str, new: str) -> None:
        if old in self.data:
            self.data[new] = self.data[old]
        if old in self.live:
            self.live[new] = self.live[old]

    def forget(self, prefix: str) -> None:
        for store in (self.data, self.live):
            for key in [k for k in store if k.startswith(prefix)]:
                del store[key]
        self.save()

    def _totals(self, key: str) -> tuple[dict, dict, dict]:
        """Heures, jours et mois. Un total incomplet est toujours trop bas : on garde le plus grand."""
        entry = self.data.get(key, {})
        hours = entry.get("hours", {})
        levels = [hours]
        for name, size in (("days", 10), ("months", 7)):
            sums: dict[str, float] = {}
            for label, wh in levels[-1].items():
                sums[label[:size]] = sums.get(label[:size], 0) + wh
            for label, wh in entry.get(name, {}).items():
                sums[label] = max(wh, sums.get(label, 0))
            levels.append(sums)
        return tuple(levels)

    def report(self, key: str, now: float | None = None) -> dict:
        _, days, months = self._totals(key)
        today = datetime.fromtimestamp(now or time.time(), TZ).date()
        return {"live": list(self.live.get(key, [])), "today": days.get(today.isoformat()),
                "yesterday": days.get((today - timedelta(days=1)).isoformat()),
                "month": months.get(today.isoformat()[:7])}

    def series(self, key: str, unit: str, at: str) -> dict:
        """Une journée heure par heure, un mois jour par jour ou une année mois par mois."""
        hours, days, months = self._totals(key)
        if unit == "day":
            source, labels = hours, [f"{at}T{h:02d}" for h in range(24)]
        elif unit == "month":
            size = calendar.monthrange(int(at[:4]), int(at[5:]))[1]
            source, labels = days, [f"{at}-{d:02d}" for d in range(1, size + 1)]
        else:
            source, labels = months, [f"{at}-{m:02d}" for m in range(1, 13)]
        # None = aucune mesure, à ne pas confondre avec zéro
        bars = [[x, round(source[x], 1) if x in source else None] for x in labels]
        known = [v for _, v in bars if v is not None]
        total = {"day": days, "month": months}.get(unit, {}).get(at, sum(known) if known else None)
        first = min((m for m, wh in months.items() if wh), default=None)
        return {"bars": bars, "total": total, "first": first}
