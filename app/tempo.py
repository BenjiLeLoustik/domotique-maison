"""Couleurs du forfait Tempo d'EDF, communes à toutes les maisons. Aucune donnée personnelle n'est envoyée.

Officiel : RTE, ou api-couleur-tempo.fr si RTE ne répond pas. Prévisions : calendrier-tempo.fr (licence CC BY 4.0).
Un jour Tempo va de 6 h à 6 h le lendemain."""
import asyncio
import logging
import time
from datetime import date, datetime, timedelta

import httpx

from .energy import TZ

log = logging.getLogger("uvicorn.error")
RTE = "https://www.services-rte.com/cms/open_data/v1/tempoLight"
BACKUP = "https://www.api-couleur-tempo.fr/api"
FORECAST = "https://www.calendrier-tempo.fr/api/predictions"
COLORS = ("bleu", "blanc", "rouge")
AHEAD = 7
EVERY, OFTEN = 3300, 600  # secondes ; plus souvent tant que la couleur de demain n'est pas publiée


def tempo_day(now: datetime) -> date:
    return (now - timedelta(hours=6)).date()


class Tempo:
    def __init__(self, transport=None):
        self.http = httpx.AsyncClient(timeout=15, transport=transport, follow_redirects=True)
        self.official: dict[str, str] = {}
        self.expected: dict[str, dict] = {}
        self.left: dict[str, int] | None = None
        self.read_at = {"official": 0.0, "expected": 0.0, "left": 0.0}

    async def _get(self, url: str):
        try:
            r = await self.http.get(url)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            return None

    async def _official(self, today: date) -> dict[str, str]:
        found, names = {}, {"BLUE": "bleu", "WHITE": "blanc", "RED": "rouge"}
        body = await self._get(RTE)
        values = body.get("values") if isinstance(body, dict) else None
        for day, color in (values if isinstance(values, dict) else {}).items():
            # « -fallback » : RTE signale une couleur par défaut, pas encore décidée.
            if color in names and str(values.get(f"{day}-fallback", "false")).lower() == "false":
                found[day] = names[color]
        for name, day in (("today", today), ("tomorrow", today + timedelta(days=1))):
            if day.isoformat() in found or day.isoformat() in self.official:
                continue
            body = await self._get(f"{BACKUP}/jourTempo/{name}")
            if isinstance(body, dict) and body.get("codeJour") in (1, 2, 3) and isinstance(body.get("dateJour"), str):
                found[body["dateJour"]] = COLORS[body["codeJour"] - 1]
        return found

    async def _expected(self) -> dict[str, dict]:
        body, found = await self._get(FORECAST), {}
        for p in (body.get("predictions") or []) if isinstance(body, dict) else []:
            try:
                chances = {c: round(float(p[f"probabilite_{c}"]) * 100) for c in COLORS}
                if all(0 <= v <= 100 for v in chances.values()) and 97 <= sum(chances.values()) <= 103:
                    found[date.fromisoformat(p["date"]).isoformat()] = chances
            except (KeyError, TypeError, ValueError):
                continue
        return found

    async def read(self, now: datetime | None = None) -> None:
        now = now or datetime.now(TZ)
        today, clock = tempo_day(now), time.time()
        unknown = (today + timedelta(days=1)).isoformat() not in self.official
        if unknown or clock - self.read_at["official"] > EVERY:
            if found := await self._official(today):
                self.official = {d: c for d, c in {**self.official, **found}.items() if d >= today.isoformat()}
                self.read_at["official"] = clock
        if clock - self.read_at["expected"] > EVERY and (found := await self._expected()):
            self.expected, self.read_at["expected"] = found, clock
        if clock - self.read_at["left"] > EVERY:
            body = await self._get(f"{BACKUP}/stats")
            left = {c: body.get(f"jours{c.capitalize()}sRestants") for c in COLORS} if isinstance(body, dict) else {}
            if left and all(isinstance(v, int) for v in left.values()):
                self.left, self.read_at["left"] = left, clock

    async def run(self) -> None:
        while True:
            try:
                await self.read()
            except Exception:
                log.exception("Tempo")
            await asyncio.sleep(OFTEN)

    def report(self, now: datetime | None = None) -> dict | None:
        """Aujourd'hui et les sept jours suivants. Une prévision vieille de plus de deux jours n'est plus montrée."""
        today, fresh = tempo_day(now or datetime.now(TZ)), time.time() - self.read_at["expected"] < 2 * 86400
        days = []  # à égalité, on annonce la couleur la plus chère
        for i in range(AHEAD + 1):
            day = (today + timedelta(days=i)).isoformat()
            chances = self.expected.get(day) if fresh else None
            color = self.official.get(day)
            days.append({"date": day, "official": color is not None, "chances": None if color else chances,
                         "color": color or (max(reversed(COLORS), key=chances.get) if chances else None)})
        return {"days": days, "left": self.left} if any(d["color"] for d in days) else None
