import asyncio
import hashlib
import ipaddress
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from . import voice
from .auth import COOKIE, LIFE, Auth, inside, suggestion
from .energy import Energy
from .hub import Hub
from .providers import ChoiceNeeded, ProviderError, server_of
from .store import Store
from .weather import Weather

# httpx écrit l'URL complète des requêtes, donc la clé Shelly : on le fait taire.
logging.getLogger("httpx").setLevel(logging.WARNING)

log = logging.getLogger("uvicorn.error")
STATIC = Path(__file__).parent / "static"
# Change à chaque mise à jour de l'interface : les pages déjà ouvertes se rechargent.
VERSION = hashlib.sha256(b"".join(f.read_bytes() for f in sorted(STATIC.iterdir()))).hexdigest()[:12]
hub: Hub
auth: Auth
hashing = asyncio.Semaphore(2)  # chaque vérification occupe 32 Mo


@asynccontextmanager
async def lifespan(_: FastAPI):
    global hub, weather, auth
    folder = os.environ.get("DATA_DIR", "data")
    hub = Hub(Store(folder), Energy(folder))
    weather = Weather(hub.store)
    auth = Auth(hub.store.db)
    if not auth.email:
        log.warning("Aucun compte de connexion : ouvrez le site pour le créer.")
    hub.start()
    reader = asyncio.create_task(weather.run())
    yield
    reader.cancel()
    await weather.http.aclose()
    await hub.stop()


app = FastAPI(title="Domotique maison", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


PUBLIC = {"/healthz", "/connexion", "/api/login", "/api/register", "/connexion.js", "/style.css", "/icon.svg", "/manifest.json"}


def set_cookie(response: Response, token: str) -> None:
    # « lax » et non « strict » : la page de connexion Shelly doit pouvoir revenir ici.
    response.set_cookie(COOKIE, token, max_age=LIFE, secure=True, httponly=True, samesite="lax")


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.url.path != "/healthz" and not auth.admits(client_ip(request)):
        log.warning("Adresse non autorisée : %s", client_ip(request))
        return Response("Accès refusé : cette connexion internet n'est pas autorisée.", 403, {"Cache-Control": "no-store"}, "text/plain")
    token = request.cookies.get(COOKIE, "")
    session = auth.check(token)
    if not session and request.url.path not in PUBLIC:
        if request.url.path == "/":
            return RedirectResponse("/connexion", 303, {"Cache-Control": "no-store"})
        return JSONResponse({"detail": "Connectez-vous."}, 401)
    # Un autre site ouvert dans le navigateur ne peut pas ajouter cet en-tête : il ne peut rien commander.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-domotique") != "1":
        return JSONResponse({"detail": "Requête refusée."}, 403)
    response = await call_next(request)
    if session == "renew" and request.url.path not in ("/api/logout", "/api/password"):
        set_cookie(response, token)
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.exception_handler(ProviderError)
async def provider_error(_: Request, e: ProviderError):
    if isinstance(e, ChoiceNeeded):
        return JSONResponse({"detail": str(e), "choices": e.choices}, 409)
    return JSONResponse({"detail": str(e)}, 400)


def local_ip(v: str) -> str:
    try:
        ip = ipaddress.IPv4Address(v)
    except ValueError:
        raise ValueError("adresse IP invalide") from None
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise ValueError("adresse hors du réseau local")
    return v


def shelly_server(v: str) -> str:
    host = re.sub(r"^https?://", "", v.lower()).split("/")[0].split(":")[0]
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.shelly\.cloud", host):
        raise ValueError("serveur inattendu (exemple : shelly-12-eu.shelly.cloud)")
    return host


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Optional_ = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Secret = Annotated[str, StringConstraints(min_length=1, max_length=500)]
LocalIP = Annotated[Text, AfterValidator(local_ip)]


class TahomaCloud(BaseModel):
    type: Literal["tahoma_cloud"]
    username: Text
    password: Secret
    gateway: Optional_ = ""


class TahomaLocal(BaseModel):
    type: Literal["tahoma_local"]
    host: LocalIP
    pin: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{4}-\d{4}-\d{4}$")]
    token: Text


class ShellyCloudAccount(BaseModel):
    type: Literal["shelly_cloud"]
    server: Annotated[Text, AfterValidator(shelly_server)]
    auth_key: Text
    device_ids: Optional_ = ""


class ShellyLogin(BaseModel):
    """`code` : autorisation renvoyée par la page de connexion de Shelly."""
    type: Literal["shelly_account"]
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ShellyLocalAccount(BaseModel):
    type: Literal["shelly_local"]
    host: LocalIP
    username: Optional_ = ""
    password: Annotated[str, StringConstraints(max_length=500)] = ""


class DemoAccount(BaseModel):
    type: Literal["demo"]


Account = Annotated[TahomaCloud | TahomaLocal | ShellyCloudAccount | ShellyLogin | ShellyLocalAccount | DemoAccount,
                    Field(discriminator="type")]


class CommandIn(BaseModel):
    devices: Annotated[list[str], Field(min_length=1, max_length=100)]
    action: str
    value: int | None = Field(None, ge=0, le=100)


class VoiceIn(BaseModel):
    texts: Annotated[list[Annotated[str, StringConstraints(max_length=300)]], Field(min_length=1, max_length=5)]
    context: Annotated[str, StringConstraints(max_length=300)] = ""
    confirmed: bool = False

    @model_validator(mode="before")
    @classmethod
    def old_page(cls, data):
        """Un onglet ouvert avant la mise à jour envoie encore `text`."""
        if isinstance(data, dict) and "texts" not in data and isinstance(data.get("text"), str):
            return {**data, "texts": [data["text"]]}
        return data


class Step(BaseModel):
    device: str
    action: Literal["open", "close", "my", "position", "on", "off", "brightness"]
    value: Annotated[int, Field(ge=0, le=100)] | None = None

    @model_validator(mode="after")
    def needs_value(self):
        if self.action in ("position", "brightness") and self.value is None:
            raise ValueError("Il manque une valeur entre 0 et 100")
        return self


class ProgramIn(BaseModel):
    id: str = ""
    name: Text
    steps: Annotated[list[Step], Field(min_length=1, max_length=100)]
    time: Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")] | None = None
    days: list[Annotated[int, Field(ge=0, le=6)]] = []


class PlaceIn(BaseModel):
    name: Text
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]


class SceneIn(BaseModel):
    id: str


class OverrideIn(BaseModel):
    device: str
    name: Text
    room: Optional_ = ""
    kind: Literal["cover", "light", "switch", "gate", "lock", "sensor", "meter"]
    hidden: bool = False


@app.get("/healthz")
async def healthz():
    return {"ok": True}


def mail(v: str) -> str:
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
        raise ValueError("adresse invalide")
    return v


def network(v: str) -> str:
    try:
        net = ipaddress.ip_network(v.strip(), strict=False)
    except ValueError:
        raise ValueError(f"« {v} » n'est pas une adresse IP") from None
    if net.prefixlen < (8 if net.version == 4 else 32):
        raise ValueError(f"« {v} » est trop large")
    return str(net.network_address) if net.num_addresses == 1 else str(net)


NewPassword = Annotated[str, StringConstraints(min_length=12, max_length=200)]


class Login(BaseModel):
    email: Annotated[str, StringConstraints(max_length=254)]
    password: Annotated[str, StringConstraints(max_length=200)]


class Register(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254), AfterValidator(mail)]
    password: NewPassword


class PasswordChange(BaseModel):
    current: Annotated[str, StringConstraints(max_length=200)]
    password: NewPassword


class Network(BaseModel):
    on: bool
    allowed: Annotated[list[Annotated[str, StringConstraints(max_length=60), AfterValidator(network)]], Field(max_length=20)]


def client_ip(request: Request) -> str:
    # Le proxy ajoute la vraie adresse en dernier ; ce qui précède peut être inventé par le visiteur.
    forwarded = request.headers.get("x-forwarded-for", "").rpartition(",")[2].strip()
    return forwarded or (request.client.host if request.client else "")


async def verify(request: Request, email: str, password: str, refusal: str, status: int) -> None:
    ip = client_ip(request)
    if auth.blocked(ip):
        raise HTTPException(429, "Trop d'essais. Réessayez dans 15 minutes.")
    auth.attempt(ip)
    async with hashing:
        good = await asyncio.to_thread(auth.matches, auth.db.read("user"), email, password)
    if not good:
        log.warning("Mot de passe refusé depuis %s", ip)
        raise HTTPException(status, refusal)
    auth.forgive(ip)


@app.get("/connexion")
def login_page():
    return FileResponse(STATIC / "connexion.html")


@app.get("/api/login")
async def login_status():
    return {"account": auth.email is not None}


@app.post("/api/login")
async def login(body: Login, request: Request, response: Response):
    if not auth.email:
        raise HTTPException(409, "Aucun compte n'existe encore. Rechargez la page pour le créer.")
    await verify(request, body.email, body.password, "E-mail ou mot de passe incorrect.", 401)
    set_cookie(response, auth.open())
    return {"ok": True}


@app.post("/api/register", status_code=201)
async def register(body: Register, response: Response):
    # Aucune attente entre la vérification et l'écriture : deux créations simultanées sont impossibles.
    if auth.email:
        raise HTTPException(409, "Un compte existe déjà. Connectez-vous.")
    auth.set_user(body.email, body.password)
    set_cookie(response, auth.open())
    return {"ok": True}


@app.post("/api/password")
async def change_password(body: PasswordChange, request: Request, response: Response):
    email = auth.email
    await verify(request, email, body.current, "Le mot de passe actuel est incorrect.", 400)
    auth.set_user(email, body.password)  # déconnecte tous les appareils
    set_cookie(response, auth.open())    # sauf celui-ci
    return {"ok": True}


@app.post("/api/network")
async def set_network(body: Network, request: Request):
    allowed = list(dict.fromkeys(body.allowed))
    if body.on and not inside(client_ip(request), allowed):
        raise HTTPException(400, f"Ajoutez d'abord votre adresse actuelle ({suggestion(client_ip(request))}), sinon vous seriez bloqué.")
    auth.db.write("network", {"on": body.on, "allowed": allowed})
    return {"ok": True}


@app.post("/api/logout")
async def logout(request: Request, response: Response, everywhere: bool = False):
    auth.close("" if everywhere else request.cookies.get(COOKIE, ""))
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")
    return {"ok": True}


@app.get("/api/me")
async def me(request: Request):
    ip = client_ip(request)
    here = suggestion(ip)
    return {"email": auth.email, "ip": here, "local": bool(here) and ipaddress.ip_network(here).is_private, "network": auth.network}


@app.get("/api/state")
async def state():
    return {"version": VERSION, "accounts": hub.accounts(), "devices": hub.devices(hidden=True), "scenes": hub.scenes(),
            "boxes": hub.boxes(), "programs": hub.programs(), "weather": weather.report()}


@app.get("/api/energy")
async def energy():
    return hub.meters()


@app.get("/api/history")
async def history(id: str, unit: Literal["day", "month", "year"], at: str):
    shape, rest = {"day": (r"\d{4}-\d\d-\d\d", ""), "month": (r"\d{4}-\d\d", "-01"), "year": (r"\d{4}", "-01-01")}[unit]
    try:
        if not re.fullmatch(shape, at, re.ASCII):
            raise ValueError
        date.fromisoformat(at + rest)
    except ValueError:
        raise HTTPException(422, "Date illisible.") from None
    if not any(d["id"] == id for d in hub.devices(hidden=True)):
        raise HTTPException(404, "Compteur introuvable.")
    return await hub.history(id, unit, at)


@app.post("/api/accounts", status_code=201)
async def add_account(account: Account):
    data = account.model_dump()
    if data["type"] == "shelly_account":
        data["server"] = server_of(data["code"])
        old = [i for i, x in hub.links.items() if x.account["type"] == "shelly_account"]
        await hub.add(data)  # se reconnecter remplace l'ancienne autorisation
        for account_id in old:
            await hub.remove(account_id)
        return {"ok": True}
    for field in ("username", "host", "server"):
        if data.get(field) and any(a["type"] == data["type"] and a.get(field) == data[field]
                                   and a.get("gateway") == data.get("gateway") for a in hub.store.accounts):
            raise HTTPException(409, "Ce compte est déjà ajouté.")
    if data["type"] == "demo" and any(a["type"] == "demo" for a in hub.store.accounts):
        raise HTTPException(409, "La maison fictive est déjà ajoutée.")
    await hub.add(data)
    return {"ok": True}


def known(account_id: str) -> str:
    if account_id not in hub.links:
        raise HTTPException(404, "Compte inconnu.")
    return account_id


@app.delete("/api/accounts/{account_id}")
async def remove_account(account_id: str):
    await hub.remove(known(account_id))
    return {"ok": True}


@app.post("/api/accounts/{account_id}/reconnect")
async def reconnect(account_id: str):
    await hub.reconnect(known(account_id))
    return {"ok": True}


@app.post("/api/command")
async def command(c: CommandIn):
    await hub.execute([(d, c.action, c.value) for d in c.devices])
    return {"ok": True}


@app.post("/api/scene")
async def scene(s: SceneIn):
    await hub.run_scene(s.id)
    return {"ok": True}


@app.post("/api/programs")
async def save_program(p: ProgramIn):
    if p.time and not p.days:
        raise HTTPException(422, "Choisissez au moins un jour.")
    if len({s.device for s in p.steps}) != len(p.steps):
        raise HTTPException(422, "Un appareil est présent deux fois.")
    return {"id": hub.save_program(p.model_dump())}


@app.delete("/api/programs/{program_id}")
async def delete_program(program_id: str):
    hub.delete_program(program_id)
    return {"ok": True}


@app.get("/api/places")
async def places(q: Annotated[str, Query(min_length=2, max_length=80)]):
    return await weather.search(q)


@app.post("/api/place")
async def choose_place(p: PlaceIn):
    await weather.choose(p.model_dump())
    return {"ok": True}


@app.delete("/api/place")
async def forget_place():
    await weather.choose(None)
    return {"ok": True}


@app.post("/api/override")
async def override(o: OverrideIn):
    if o.device not in {d["id"] for d in hub.devices(hidden=True)}:
        raise HTTPException(404, "Appareil inconnu.")
    hub.store.overrides[o.device] = o.model_dump(exclude={"device"})
    hub.store.save()
    return {"ok": True}


def outside() -> list[dict]:
    """La météo, vue par la voix comme une sonde de plus."""
    report = weather.report()
    if not report or report["temperature"] is None:
        return []
    return [{"id": "meteo", "name": "Extérieur", "room": "", "kind": "sensor", "caps": [], "available": True,
             "state": {"temperature": report["temperature"]}}]


@app.post("/api/voice")
async def say(v: VoiceIn):
    r = voice.hear(v.texts, v.context, hub.devices() + outside(), hub.scenes())
    if not r.ok and not r.refused:
        log.info("Voix non comprise : %s (contexte : %s)", v.texts, v.context or "aucun")
    if r.confirm and not v.confirmed:
        return {"ok": True, "confirm": True, "reply": f"{r.reply} Je confirme ?"}
    if r.commands:
        await hub.execute(r.commands)
    for s in r.scenes:
        await hub.run_scene(s)
    # Une question (« Lequel ? ») attend une suite.
    return {"ok": r.ok, "confirm": False, "reply": r.reply, "question": not r.ok and "?" in r.reply}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


app.mount("/", StaticFiles(directory=STATIC))
