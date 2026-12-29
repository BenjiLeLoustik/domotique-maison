"""Météo de la commune choisie, par Open-Meteo (sans compte ni clé).

Seuls le nom cherché et des coordonnées arrondies au kilomètre environ quittent la maison."""
import asyncio
import logging
import time

import httpx

from .energy import TZ
from .providers import ProviderError
from .store import Store

log = logging.getLogger("uvicorn.error")
PERIOD, TOO_OLD = 900, 7200
NOW = {"temperature": "temperature_2m", "feels": "apparent_temperature", "humidity": "relative_humidity_2m",
       "code": "weather_code", "wind": "wind_speed_10m", "day": "is_day"}
HOURS = {"temperature": "temperature_2m", "rain": "precipitation_probability", "code": "weather_code", "day": "is_day"}
DAYS = {"code": "weather_code", "max": "temperature_2m_max", "min": "temperature_2m_min", "rain": "precipitation_probability_max",
        "water": "precipitation_sum", "wind": "wind_speed_10m_max", "uv": "uv_index_max", "sunrise": "sunrise", "sunset": "sunset"}


def table(block, names: dict, first: str = "") -> list[dict]:
    """Colonnes d'Open-Meteo -> une ligne par heure ou par jour, à partir de `first`."""
    block = block if isinstance(block, dict) else {}
    return [{"at": at, **{k: (block.get(v) or [])[i] if i < len(block.get(v) or []) else None for k, v in names.items()}}
            for i, at in enumerate(block.get("time") or []) if at >= first]


class Weather:
    def __init__(self, store: Store, transport=None):
        self.store = store
        self.http = httpx.AsyncClient(timeout=10, transport=transport)
        self.wake = asyncio.Event()
        self.temperature: float | None = None
        self.forecast: dict | None = None
        self.read_at = 0.0

    async def _get(self, url: str, params: dict) -> dict:
        try:
            r = await self.http.get(url, params=params)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            raise ProviderError("Le service météo ne répond pas.") from None

    async def search(self, name: str) -> list[dict]:
        body = await self._get("https://geocoding-api.open-meteo.com/v1/search",
                               {"name": name, "count": 8, "language": "fr", "format": "json"})
        return [{"name": x["name"], "detail": ", ".join(dict.fromkeys(v for v in (x.get("admin2"), x.get("admin1"), x.get("country")) if v)),
                 "latitude": round(x["latitude"], 2), "longitude": round(x["longitude"], 2)} for x in body.get("results") or []]

    async def choose(self, place: dict | None) -> None:
        self.store.data["place"] = place
        self.store.save()
        self.temperature, self.forecast, self.read_at = None, None, 0.0
        self.wake.set()

    async def read(self) -> None:
        place = self.store.data.get("place")
        if not place:
            return
        body = await self._get("https://api.open-meteo.com/v1/forecast", {
            "latitude": place["latitude"], "longitude": place["longitude"], "timezone": str(TZ), "forecast_days": 7,
            "current": ",".join(NOW.values()), "hourly": ",".join(HOURS.values()), "daily": ",".join(DAYS.values())})
        current = body.get("current") or {}
        value = current.get("temperature_2m")
        if isinstance(value, (int, float)) and self.store.data.get("place") == place:
            self.temperature, self.read_at = round(value, 1), time.time()
            self.forecast = {"now": {k: current.get(v) for k, v in NOW.items()},
                             "hours": table(body.get("hourly"), HOURS, str(current.get("time", ""))[:13])[:25],
                             "days": table(body.get("daily"), DAYS)}

    async def run(self) -> None:
        failures = 0
        while True:
            self.wake.clear()
            pause = PERIOD
            try:
                await self.read()
                failures = 0
            except ProviderError as e:
                log.warning("%s", e)
                pause = min(300, 5 * 3 ** failures)  # 5 s, 15 s, 45 s…
                failures += 1
            except Exception:
                log.exception("Météo")
            try:
                await asyncio.wait_for(self.wake.wait(), pause)
            except TimeoutError:
                pass

    def report(self) -> dict | None:
        place = self.store.data.get("place")
        if not place:
            return None
        fresh = time.time() - self.read_at < TOO_OLD
        return {"place": place["name"], "temperature": self.temperature if fresh else None,
                "read_at": self.read_at or None, "forecast": self.forecast if fresh else None}
