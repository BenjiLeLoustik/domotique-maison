"""Garde chaque compte connecté et rassemble les appareils."""
import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta

from .energy import TZ, Energy
from .motion import Motion
from .providers import TYPES, AuthError, Provider, ProviderError, Unconfirmed
from .store import Store

log = logging.getLogger("uvicorn.error")
LABELS = {"tahoma_cloud": "TaHoma (cloud)", "tahoma_local": "TaHoma (local)",
          "shelly_account": "Shelly Cloud Control", "shelly_cloud": "Shelly (clé cloud)", "shelly_local": "Shelly (local)", "demo": "Maison fictive"}


class Link:
    def __init__(self, account: dict, provider: Provider | None = None):
        self.account = account
        self.provider = provider
        self.status = "ok" if provider else "connecting"
        self.error = ""
        self.wake = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.history: asyncio.Task | None = None

    async def run(self) -> None:
        delay = 10.0
        while True:
            self.wake.clear()
            try:
                if self.provider is None:
                    fresh = TYPES[self.account["type"]](self.account)
                    try:
                        await fresh.connect()
                    except BaseException:
                        await fresh.close()
                        raise
                    self.provider = fresh
                else:
                    await self.provider.poll()
                self.status, self.error, delay = "ok", "", 10.0
                pause = self.provider.interval
            except AuthError as e:
                self.status, self.error = "error", str(e)
                if self.provider is None:
                    return  # insister ferait bloquer le compte ; l'utilisateur peut reconnecter
                # La session a peut-être seulement expiré : une nouvelle connexion, pas plus.
                await self.provider.close()
                self.provider, pause = None, 60.0
            except Exception as e:
                if not isinstance(e, ProviderError):
                    log.exception("Compte %s", self.account["type"])
                self.status = "error"
                self.error = str(e) if isinstance(e, ProviderError) else "Erreur inattendue (voir les journaux)."
                pause, delay = delay, min(delay * 2, 300)
            try:
                await asyncio.wait_for(self.wake.wait(), pause)
                await asyncio.sleep(0.6)  # laisse le temps à l'appareil de réagir
            except TimeoutError:
                pass

    async def stop(self) -> None:
        tasks = [t for t in (self.task, self.history) if t]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.provider:
            await self.provider.close()


class Hub:
    def __init__(self, store: Store, energy: Energy):
        self.store = store
        self.energy = energy
        self.links: dict[str, Link] = {}
        self.pending: dict[str, dict] = {}  # commandes marche/arrêt en attente de confirmation
        self._fetched: dict[tuple, float] = {}  # périodes déjà demandées au cloud
        self.runs: dict[str, dict] = {}  # dernier lancement de chaque programme
        self.boots: dict[str, dict] = {}
        self.motion = Motion(store)

    def start(self) -> None:
        for account in self.store.accounts:
            self._launch(Link(account))
        self.recorder = asyncio.create_task(self._record())
        self.scheduler = asyncio.create_task(self._schedule())

    async def _record(self) -> None:
        while True:
            for account_id, link in self.links.items():
                if link.provider and link.status == "ok":
                    for d in link.provider.devices():
                        if d["available"]:
                            self.energy.observe(f"{account_id}:{d['id']}", d["state"])
            self._watch_boots()
            try:
                self.energy.maybe_save()
            except OSError:
                log.exception("Relevé d'énergie non enregistré")
            await asyncio.sleep(5)

    async def _import_history(self, link: Link) -> None:
        await asyncio.sleep(30)  # laisse la connexion s'établir
        while True:
            pause = 10
            if link.provider and link.status == "ok":
                try:
                    for native, hours in (await link.provider.history()).items():
                        self.energy.merge(f"{link.account['id']}:{native}", hours)
                    wait = await self._import_periods(link)
                    self.energy.save()
                    pause = 1800 if wait else 6 * 3600
                except ProviderError as e:
                    log.warning("Historique : %s", e)
                    pause = 3600
                except Exception:
                    log.exception("Historique")
                    pause = 3600
            await asyncio.sleep(pause)

    async def _import_periods(self, link: Link) -> bool:
        """Récupère l'essentiel de l'historique du cloud ; le détail ancien est lu à la demande."""
        now, found = datetime.now(TZ), False
        for d in link.provider.devices():
            if d["kind"] != "meter":
                continue
            key, today = f"{link.account['id']}:{d['id']}", now.date()
            for unit, at in (("day", today), ("day", today - timedelta(days=1)), ("month", today)):
                found |= await self._fetch(key, unit, at.isoformat()[:7 if unit == "month" else 10])
            for year in range(now.year, now.year - 10, -1):
                if not await self._fetch(key, "year", str(year)):
                    break
        return found

    async def _fetch(self, key: str, unit: str, at: str) -> bool:
        """Vrai si le cloud a des mesures. Une période terminée n'est demandée qu'une fois."""
        link, native = self._link(key)
        name = {"day": "hours", "month": "days", "year": "months"}[unit]
        current = datetime.now(TZ).isoformat().startswith(at)
        asked = self._fetched.get((key, unit, at))
        if asked is None or current and time.monotonic() - asked > 300:
            values = await link.provider.period(native, unit, at)
            if values is None:
                return False
            if name == "hours":
                self.energy.merge(key, values)
            else:
                self.energy.merge_totals(key, name, values)
            self._fetched[key, unit, at] = time.monotonic()
        return any(x.startswith(at) for x in self.energy.data.get(key, {}).get(name, {}))

    async def history(self, key: str, unit: str, at: str) -> dict:
        problem = None
        try:
            await self._fetch(key, unit, at)
        except ProviderError as e:  # ce qui est déjà connu reste consultable
            problem = str(e)
        return {**self.energy.series(key, unit, at), "problem": problem}

    def _launch(self, link: Link) -> None:
        self.links[link.account["id"]] = link
        link.task = asyncio.create_task(link.run())
        link.history = asyncio.create_task(self._import_history(link))

    async def stop(self) -> None:
        self.recorder.cancel()
        self.scheduler.cancel()
        self.energy.save()
        await asyncio.gather(*(link.stop() for link in self.links.values()))

    async def add(self, config: dict) -> None:
        """N'enregistre le compte que s'il fonctionne."""
        account = {**config, "id": uuid.uuid4().hex[:8]}
        provider = TYPES[account["type"]](account)
        try:
            await provider.connect()
        except BaseException:
            await provider.close()
            raise
        self.store.accounts.append(account)
        self._adopt(account["id"], provider)
        self.store.save()
        self._launch(Link(account, provider))

    def _adopt(self, account_id: str, provider: Provider) -> None:
        """Un même Shelly ajouté d'une autre façon garde ses noms et son relevé."""
        for other, link in self.links.items():
            if link.account["type"].startswith("shelly_"):
                for d in provider.devices():
                    old, key = f"{other}:{d['id']}", f"{account_id}:{d['id']}"
                    if old in self.store.overrides:
                        self.store.overrides[key] = dict(self.store.overrides[old])
                    self.energy.adopt(old, key)

    async def remove(self, account_id: str) -> None:
        link = self.links.pop(account_id)
        await link.stop()
        self.store.data["accounts"] = [a for a in self.store.accounts if a["id"] != account_id]
        for key in [k for k in self.store.overrides if k.startswith(account_id + ":")]:
            del self.store.overrides[key]
        for key in [k for k in self.motion.known if k.startswith(account_id + ":")]:
            del self.motion.known[key]
        self.store.save()
        self.energy.forget(account_id + ":")

    async def reconnect(self, account_id: str) -> None:
        link = self.links[account_id]
        await link.stop()
        self._launch(Link(link.account))

    def accounts(self) -> list[dict]:
        """Sans aucun secret."""
        return [{"id": i, "type": x.account["type"], "label": LABELS[x.account["type"]],
                 "detail": x.account.get("username") if x.account["type"] == "tahoma_cloud"
                 else x.account.get("host") or x.account.get("server") or "",
                 "status": x.status, "error": x.error,
                 "devices": len(x.provider.devices()) if x.provider else 0} for i, x in self.links.items()]

    def devices(self, hidden: bool = False) -> list[dict]:
        out = []
        for account_id, link in self.links.items():
            for d in link.provider.devices() if link.provider else []:
                key = f"{account_id}:{d['id']}"
                over = self.store.overrides.get(key, {})
                d = {**d, "id": key, "group": f"{account_id}:{d['group']}", "source": link.account["type"],
                     "hidden": False, "native_kind": d["kind"], **over}
                d["available"] = d["available"] and link.status == "ok"
                self._follow(key, d)
                changed = d.pop("changed", None)
                if d["kind"] == "cover" and d["available"] and (run := self.motion.observe(key, d["state"], changed, time.time())):
                    d["motion"] = run
                if hidden or not d["hidden"]:
                    out.append(d)
        return out

    def _follow(self, key: str, d: dict) -> None:
        """L'appareil met parfois plusieurs secondes à confirmer : on l'indique au lieu de laisser croire à un échec."""
        p = self.pending.get(key)
        if not p:
            return
        now = time.monotonic()
        if d["state"].get("on") == (p["action"] == "on"):
            del self.pending[key]
        elif now < p["until"]:
            d["pending"] = p["action"]
        elif now < p["until"] + 20:
            d["notice"] = "Commande non confirmée"
        else:
            del self.pending[key]

    def boxes(self) -> list[dict]:
        out = []
        for i, x in self.links.items():
            for b in x.provider.boxes() if x.provider else []:
                key = f"{i}:{b['id']}"
                out.append({**b, "id": key, "online": b["online"] and x.status == "ok",
                            "reboots": self.boots.get(key, {}).get("times", [])})
        return out

    def _watch_boots(self) -> None:
        """La durée de marche qui redescend trahit un redémarrage du boîtier."""
        now = time.time()
        for i, x in self.links.items():
            for b in x.provider.boxes() if x.provider and x.status == "ok" else []:
                if (uptime := b.get("uptime")) is None:
                    continue
                seen = self.boots.setdefault(f"{i}:{b['id']}", {"uptime": uptime, "times": []})
                if uptime < seen["uptime"]:
                    seen["times"].append(round(now - uptime))
                    log.warning("%s a redémarré", b["name"])
                seen["uptime"] = uptime
                seen["times"] = [t for t in seen["times"] if t > now - 86400]

    def meters(self) -> dict[str, dict]:
        return {d["id"]: self.energy.report(d["id"]) for d in self.devices()
                if "power" in d["state"] or "energy" in d["state"]}

    def scenes(self) -> list[dict]:
        """Un programme créé ici remplace le scénario TaHoma du même nom."""
        own = [{"id": f"prog:{p['id']}", "name": p["name"]} for p in self.store.programs]
        names = {p["name"].casefold() for p in own}
        return own + [{"id": f"{i}:{s['id']}", "name": s["name"]} for i, x in self.links.items()
                      for s in (x.provider.scenes() if x.provider else []) if s["name"].casefold() not in names]

    # ---------- Programmes ----------
    def programs(self) -> list[dict]:
        return [{**p, "last": self.runs.get(p["id"])} for p in self.store.programs]

    def save_program(self, program: dict) -> str:
        known = {d["id"]: d for d in self.devices(hidden=True)}
        old = next((p for p in self.store.programs if p["id"] == program["id"]), None)
        kept = {s["device"] for s in old["steps"]} if old else set()
        for s in program["steps"]:
            d = known.get(s["device"])
            if d is None and s["device"] in kept:
                continue  # appareil momentanément absent : on garde son réglage
            if d is None or d["kind"] in ("gate", "lock") or s["action"] not in d["caps"]:
                raise ProviderError("Un appareil de ce programme ne peut pas faire cette action.")
        if any(p["name"].casefold() == program["name"].casefold() and p is not old for p in self.store.programs):
            raise ProviderError("Un autre programme porte déjà ce nom.")
        if old:
            old.update(program)
        elif program["id"]:
            raise ProviderError("Ce programme n'existe plus.")
        else:
            program["id"] = uuid.uuid4().hex[:8]
            self.store.programs.append(program)
        self.store.save()
        return program["id"]

    def delete_program(self, program_id: str) -> None:
        self.store.data["programs"] = [p for p in self.store.programs if p["id"] != program_id]
        self.runs.pop(program_id, None)
        self.store.save()

    async def run_program(self, program_id: str) -> None:
        """Chaque compte est commandé à part : une panne de l'un n'empêche pas l'autre."""
        program = next((p for p in self.store.programs if p["id"] == program_id), None)
        if program is None:
            raise ProviderError("Ce programme n'existe plus.")
        known = {d["id"]: d for d in self.devices(hidden=True)}
        batches: dict[str, list] = {}
        problems = []
        for s in program["steps"]:
            d = known.get(s["device"])
            if d is None or not d["available"]:
                problems.append(f"{d['name'] if d else 'un appareil'} : hors ligne.")
            elif s["action"] in ("on", "off") and d["state"].get("on") == (s["action"] == "on") and not d.get("pending"):
                continue  # déjà dans le bon état
            else:
                batches.setdefault(s["device"].partition(":")[0], []).append((s["device"], s["action"], s.get("value")))
        for r in await asyncio.gather(*(self.execute(b) for b in batches.values()), return_exceptions=True):
            if isinstance(r, ProviderError):
                problems.append(str(r))
            elif isinstance(r, BaseException):
                raise r
        self.runs[program_id] = {"at": time.time(), "problem": " ".join(problems) or None}
        if problems:
            raise ProviderError(f"{program['name']} n'est pas complet. {' '.join(problems)}")

    def due(self, since: float, now: float) -> list[str]:
        """Programmes dont l'heure est passée entre deux contrôles. Après une longue coupure
        (ordinateur en veille), on ne rattrape rien : un volet ne doit pas s'ouvrir des heures plus tard."""
        found = []
        for minute in range(max(int(since // 60) + 1, int(now // 60) - 5), int(now // 60) + 1):
            t = datetime.fromtimestamp(minute * 60, TZ)
            found += [p["id"] for p in self.store.programs
                      if p.get("time") == t.strftime("%H:%M") and t.weekday() in p["days"] and p["id"] not in found]
        return found

    async def _schedule(self) -> None:
        last, running = time.time(), set()
        while True:
            await asyncio.sleep(5)
            now = time.time()
            for program_id in self.due(last, now):
                task = asyncio.create_task(self._run_alone(program_id))
                running.add(task)
                task.add_done_callback(running.discard)
            last = now

    async def _run_alone(self, program_id: str) -> None:
        try:
            await self.run_program(program_id)
            log.info("Programme %s lancé à l'heure prévue", program_id)
        except ProviderError as e:
            log.warning("Programme : %s", e)
        except Exception:
            log.exception("Programme")

    def _link(self, key: str) -> tuple[Link, str]:
        account_id, _, native = key.partition(":")
        link = self.links.get(account_id)
        if not link or not link.provider:
            raise ProviderError("Ce compte n'est pas connecté.")
        return link, native

    async def execute(self, commands: list[tuple[str, str, int | None]]) -> None:
        known = {d["id"]: d for d in self.devices(hidden=True)}
        batches: dict[str, tuple[Link, list]] = {}
        for key, action, value in commands:
            if key not in known:
                raise ProviderError("Appareil inconnu.")
            if action not in known[key]["caps"]:
                raise ProviderError("Cet appareil ne sait pas faire cette action.")
            if action in ("position", "brightness") and value is None:
                raise ProviderError("Il manque une valeur entre 0 et 100.")
            if known[key].get("pending"):
                raise ProviderError(f"{known[key]['name']} : la commande précédente est encore en cours.")
            link, native = self._link(key)
            batches.setdefault(link.account["id"], (link, []))[1].append((native, action, value))
        for key, action, _ in commands:
            if action in ("on", "off") and known[key]["state"].get("on") is not None:
                self.pending[key] = {"action": action, "until": time.monotonic() + 30}
        for key, action, value in commands:
            if known[key]["kind"] == "cover":
                self.motion.command(key, known[key]["state"], action, value, time.time())
        results = await asyncio.gather(*(x.provider.execute(b) for x, b in batches.values()), return_exceptions=True)
        for link, _ in batches.values():
            link.wake.set()
        for (link, batch), r in zip(batches.values(), results):
            keys = [f"{link.account['id']}:{native}" for native, _, _ in batch]
            if isinstance(r, Unconfirmed) and all(k in self.pending for k in keys):
                continue  # l'état dira si elle est passée
            if isinstance(r, BaseException):
                for k in keys:
                    self.pending.pop(k, None)
                    self.motion.cancel(k)
                raise r

    async def run_scene(self, key: str) -> None:
        if key.startswith("prog:"):
            return await self.run_program(key[5:])
        link, native = self._link(key)
        if native not in {s["id"] for s in link.provider.scenes()}:
            raise ProviderError("Scénario inconnu.")
        await link.provider.run_scene(native)
        link.wake.set()
